import asyncio
import logging
import subprocess
import sys
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# Pause before ffmpeg is started again after it died; doubles up to the maximum
# while it keeps dying right away (e.g. icecast is down)
RESTART_MIN_DELAY = 1.0
RESTART_MAX_DELAY = 30.0
# Ran at least this long: the next failure starts the backoff from scratch
HEALTHY_RUN_SECONDS = 60.0

SAMPLE_RATE = 48000
CHANNELS = 2


def relay_command() -> list[str]:
    """
    The silence filler, as a program of its own. It must not live inside the bot
    process: whatever keeps the bot busy for a second (a long C call that holds
    the GIL, a starved interpreter) would then stop the audio for everybody, and
    every stopped second leaves all listeners a second further behind.
    """
    return [sys.executable, "-u", str(Path(__file__).with_name("pcm_relay.py"))]


def capture_command() -> list[str]:
    """Reads what the streaming mpv plays into the ALSA loopback, as raw PCM."""
    return [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-f",
        "alsa",
        "-ac",
        str(CHANNELS),
        "-ar",
        str(SAMPLE_RATE),
        "-i",
        "hw:Loopback,1",
        "-f",
        "s16le",
        "-ac",
        str(CHANNELS),
        "-ar",
        str(SAMPLE_RATE),
        # do not sit on the last samples of a song until the next one starts
        "-flush_packets",
        "1",
        "pipe:1",
    ]


def encoder_command() -> list[str]:
    """Encodes raw PCM from stdin and sends it to icecast."""
    return [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-f",
        "s16le",
        "-ac",
        str(CHANNELS),
        "-ar",
        str(SAMPLE_RATE),
        "-i",
        "pipe:0",
        "-c:a",
        "libopus",
        "-b:a",
        "128k",
        # Constant bitrate. With variable bitrate silence shrinks to ~0.5 KB/s
        # (music is ~16 KB/s), and everything between ffmpeg and the player
        # that waits for a few KB before passing data on (proxies, the
        # browser's own read buffer) then holds the stream for tens of
        # seconds: the player freezes and, after it continues, stays behind.
        "-vbr",
        "off",
        "-content_type",
        "application/ogg",
        # Send data out at once. By default ffmpeg collects Ogg pages for a
        # second and the output buffer (32 KB) is written only when full.
        # Music fills it in ~2 s, but silence encodes to a few bytes per frame,
        # so it can take minutes: the end of a song and the silence after it
        # stay inside ffmpeg while the listeners' players are starved.
        "-page_duration",
        "100000",
        "-flush_packets",
        "1",
        "-f",
        "ogg",
        "icecast://source:RadioKPI@localhost:8001/stream",
    ]


class FFmpegStreamer:
    """
    Pushes the audio loopback to icecast:

        ALSA loopback -> ffmpeg (capture) -> pcm_relay -> ffmpeg (encoder) -> icecast

    pcm_relay is what keeps the stream going while nothing is played. The
    loopback gives no samples then, so a single ffmpeg from the loopback to
    icecast stops producing the stream, and listeners' players freeze and fall
    behind real time (see SilenceFiller). The three programs are connected by
    pipes directly, the bot only starts, watches and restarts them.

    start() is safe to call any number of times, also concurrently: it starts
    the pipeline only if it is not running. A watcher restarts it whenever a
    part dies on its own (ALSA hiccup, icecast restart, ...), because without
    the encoder the /stream mount is gone and every listener's stream just stops.
    """

    def __init__(self):
        self.capture: subprocess.Popen | None = None
        self.relay: subprocess.Popen | None = None
        self.encoder: subprocess.Popen | None = None
        self._lock = asyncio.Lock()
        self._stopping = False
        self._watcher: asyncio.Task | None = None

    @property
    def proc(self) -> subprocess.Popen | None:
        return self.encoder

    def _parts(self) -> list[subprocess.Popen | None]:
        # locals: a cleanup running in a thread may reset the attributes
        return [self.capture, self.relay, self.encoder]

    def is_running(self) -> bool:
        parts = self._parts()
        return all(p is not None and p.poll() is None for p in parts)

    async def start(self):
        async with self._lock:
            self._stopping = False
            if self.is_running():
                return

            await self._cleanup()
            self._spawn()
            if self._watcher is None or self._watcher.done():
                self._watcher = asyncio.create_task(self._watch())

    def _spawn(self) -> None:
        started: list[subprocess.Popen] = []
        try:
            capture = subprocess.Popen(
                capture_command(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            started.append(capture)
            relay = subprocess.Popen(
                relay_command(),
                stdin=capture.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            started.append(relay)
            # the pipe now belongs to the next program; our copy must go,
            # or the end of the pipe never reaches it when a part dies
            assert capture.stdout is not None
            capture.stdout.close()
            encoder = subprocess.Popen(
                encoder_command(),
                stdin=relay.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            started.append(encoder)
            assert relay.stdout is not None
            relay.stdout.close()
        except BaseException:
            for proc in started:
                proc.kill()
            raise

        self.capture, self.relay, self.encoder = capture, relay, encoder
        print(
            f"Started ffmpeg: capture PID {capture.pid}, relay PID {relay.pid}, "
            f"encoder PID {encoder.pid}"
        )

        for proc, label in ((capture, "capture"), (relay, "relay"), (encoder, "encoder")):
            threading.Thread(
                target=self._read_stderr,
                args=(proc, label),
                name=f"ffmpeg-{label}-log",
                daemon=True,
            ).start()

    @staticmethod
    def _read_stderr(proc: subprocess.Popen, label: str) -> None:
        assert proc.stderr is not None
        try:
            for line in iter(proc.stderr.readline, b""):
                print(f"ffmpeg {label}: {line.decode(errors='ignore').rstrip()}")
        except (OSError, ValueError):
            pass

    async def _watch(self):
        loop = asyncio.get_running_loop()
        delay = RESTART_MIN_DELAY

        while not self._stopping:
            started = loop.time()
            while not self._stopping and self.is_running():
                await asyncio.sleep(0.5)
            if self._stopping:
                return

            if loop.time() - started >= HEALTHY_RUN_SECONDS:
                delay = RESTART_MIN_DELAY
            exits = [p.poll() if p else None for p in self._parts()]
            print(
                "ffmpeg pipeline stopped "
                f"(exit codes capture/relay/encoder = {exits}), "
                f"restarting in {delay:.0f}s"
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, RESTART_MAX_DELAY)

            async with self._lock:
                if self._stopping:
                    return
                if self.is_running():
                    continue  # start() was faster
                try:
                    await self._cleanup()
                    self._spawn()
                except Exception:
                    # nothing is running, so the loop above comes straight back
                    # here after a longer pause
                    logger.exception("Could not restart ffmpeg")

    async def _cleanup(self):
        await asyncio.to_thread(self._terminate_all)

    def _terminate_all(self) -> None:
        """Stops whatever is left of the pipeline (blocking, run in a thread)."""
        procs = [p for p in self._parts() if p is not None]
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                print("ffmpeg did not exit, killing it...")
                proc.kill()
                proc.wait()
        self.capture = self.relay = self.encoder = None

    async def stop(self):
        self._stopping = True
        if self._watcher is not None:
            self._watcher.cancel()
            self._watcher = None

        if any(p is not None for p in self._parts()):
            print("Stopping ffmpeg process...")
            await self._cleanup()
            print("ffmpeg stopped")


ffmpeg_streamer = FFmpegStreamer()
