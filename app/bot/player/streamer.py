import asyncio
import logging

logger = logging.getLogger(__name__)

# Pause before ffmpeg is started again after it died; doubles up to the maximum
# while it keeps dying right away (e.g. icecast is down)
RESTART_MIN_DELAY = 1.0
RESTART_MAX_DELAY = 30.0
# Ran at least this long: the next failure starts the backoff from scratch
HEALTHY_RUN_SECONDS = 60.0


class FFmpegStreamer:
    """
    Pushes the audio loopback to icecast with ffmpeg.

    start() is safe to call any number of times, also concurrently: it starts
    ffmpeg only if it is not running. A watcher restarts ffmpeg whenever it
    exits on its own (ALSA hiccup, icecast restart, ...), because without ffmpeg
    the /stream mount is gone and every listener's stream just stops.
    """

    def __init__(self):
        self.proc = None
        self._lock = asyncio.Lock()
        self._stopping = False
        self._watcher: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self):
        async with self._lock:
            self._stopping = False
            if self.is_running():
                return

            await self._spawn()
            if self._watcher is None or self._watcher.done():
                self._watcher = asyncio.create_task(self._watch())

    async def _spawn(self):
        ffmpeg_cmd = [
            "ffmpeg",
            "-nostdin",
            "-f",
            "alsa",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-i",
            "hw:Loopback,1",
            "-c:a",
            "libopus",
            "-b:a",
            "128k",
            "-vbr",
            "on",
            "-content_type",
            "application/ogg",
            "-f",
            "ogg",
            "icecast://source:RadioKPI@localhost:8001/stream",
        ]

        self.proc = await asyncio.create_subprocess_exec(
            *ffmpeg_cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        print(f"Started ffmpeg with PID {self.proc.pid}")

        self._stderr_task = asyncio.create_task(self._read_stderr(self.proc))

    async def _watch(self):
        loop = asyncio.get_running_loop()
        delay = RESTART_MIN_DELAY

        while not self._stopping:
            proc = self.proc
            started = loop.time()
            code = await proc.wait()
            if self._stopping:
                return

            if loop.time() - started >= HEALTHY_RUN_SECONDS:
                delay = RESTART_MIN_DELAY
            print(f"ffmpeg exited with code {code}, restarting in {delay:.0f}s")
            await asyncio.sleep(delay)
            delay = min(delay * 2, RESTART_MAX_DELAY)

            async with self._lock:
                if self._stopping:
                    return
                if self.is_running():
                    continue
                try:
                    await self._spawn()
                except Exception:
                    # self.proc is still the dead one, so the next iteration
                    # comes straight back here after a longer pause
                    logger.exception("Could not restart ffmpeg")

    @staticmethod
    async def _read_stderr(proc):
        assert proc.stderr is not None
        buffer = b""
        while True:
            chunk = await proc.stderr.read(1024)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                print(f"ffmpeg: {line.decode(errors='ignore').rstrip()}")

    async def stop(self):
        self._stopping = True
        if self._watcher is not None:
            self._watcher.cancel()
            self._watcher = None

        if self.proc and self.proc.returncode is None:
            print("Stopping ffmpeg process...")
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                print("ffmpeg did not exit, killing it...")
                self.proc.kill()
                await self.proc.wait()
            print("ffmpeg stopped")


ffmpeg_streamer = FFmpegStreamer()
