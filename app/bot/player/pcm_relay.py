import sys
import threading
import time
from typing import BinaryIO

# This file is also run as a program (see main() below), outside of the bot's
# process: it must import nothing but the standard library.


def _warn(message: str) -> None:
    # stderr: when run as a program, stdout carries the audio
    print(message, file=sys.stderr, flush=True)


class SilenceFiller:
    """
    Copies raw PCM from `source` to `sink` in real time and fills every moment
    without audio with silence.

    Why: the stream is captured from an ALSA loopback. While nothing is played
    into it (between songs, while the next song is being downloaded) the
    loopback delivers NO samples and the capture simply waits. The encoder then
    produces nothing either, so the stream's timeline stops while the wall
    clock keeps going: listeners' players run dry ("loading" with a frozen
    timer) and later continue from where they stopped, minutes behind the live
    broadcast. With silence filled in, the timeline always matches real time.

    Audio is passed through unchanged (bit for bit) and in order; the only
    thing added is zeros. It runs in threads of its own, and in production as a
    separate process (python pcm_relay.py < capture | encoder), so that neither
    a busy asyncio loop nor a long-running C call in the bot that holds the GIL
    can stop the sound.
    """

    def __init__(
        self,
        source: BinaryIO,
        sink: BinaryIO,
        *,
        sample_rate: int = 48000,
        channels: int = 2,
        sample_width: int = 2,
        chunk_ms: int = 20,
        prefill_ms: int = 100,
        max_buffer_ms: int = 500,
        flush_after_ms: int = 60,
    ):
        self._source = source
        self._sink = sink

        self._frame = channels * sample_width
        bytes_per_ms = sample_rate * self._frame / 1000
        self._chunk_bytes = int(bytes_per_ms * chunk_ms) // self._frame * self._frame
        self._chunk_seconds = self._chunk_bytes / (sample_rate * self._frame)
        self._prefill_bytes = int(bytes_per_ms * prefill_ms)
        self._max_bytes = int(bytes_per_ms * max_buffer_ms)
        self._flush_after = flush_after_ms / 1000
        self._silence = bytes(self._chunk_bytes)

        self._buf = bytearray()
        self._lock = threading.Lock()
        self._last_data = 0.0
        self._stop = threading.Event()
        self._started_at = 0.0
        self.source_ended = threading.Event()
        self.sink_failed = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def alive(self) -> bool:
        return (
            not self._stop.is_set()
            and not self.source_ended.is_set()
            and not self.sink_failed.is_set()
        )

    def start(self) -> None:
        self._started_at = time.monotonic()
        self._threads = [
            threading.Thread(target=self._read_loop, name="pcm-read", daemon=True),
            threading.Thread(target=self._write_loop, name="pcm-write", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            # the reader may sit in a blocking read until its pipe is closed
            if t.name == "pcm-write":
                t.join(timeout=2)

    def _running_for(self) -> float:
        return time.monotonic() - self._started_at

    def _read_loop(self) -> None:
        read = getattr(self._source, "read1", None) or self._source.read
        try:
            while not self._stop.is_set():
                data = read(65536)
                if not data:
                    break
                with self._lock:
                    self._buf += data
                    self._last_data = time.monotonic()
        except (OSError, ValueError):
            pass  # the pipe was closed under us
        finally:
            self.source_ended.set()

    def _next_chunk(self, playing: bool, now: float) -> tuple[bytes, bool]:
        """Returns what to send in this tick and whether we are in 'playing'."""
        chunk = self._chunk_bytes
        with self._lock:
            # only whole frames: a chunk that ends in the middle of a frame
            # would swap the channels for the rest of the stream
            avail = len(self._buf) - len(self._buf) % self._frame

            if avail > self._max_bytes:
                # we are consuming slower than the audio arrives: skip the
                # oldest part instead of lagging further and further behind
                drop = (avail - self._prefill_bytes) // self._frame * self._frame
                del self._buf[:drop]
                avail -= drop

            if not playing and avail >= self._prefill_bytes:
                playing = True

            if playing:
                if avail >= chunk:
                    out = bytes(self._buf[:chunk])
                    del self._buf[:chunk]
                    return out, True
                # ran dry: pad what is left and collect a little first again
                out = bytes(self._buf[:avail]) + bytes(chunk - avail)
                del self._buf[:avail]
                return out, False

            # idle. A short tail (end of a song) is below the prefill level:
            # do not keep it until the next song, send it once the audio stopped
            if avail and now - self._last_data >= self._flush_after:
                take = min(avail, chunk)
                out = bytes(self._buf[:take]) + bytes(chunk - take)
                del self._buf[:take]
                return out, False

        return self._silence, False

    def _write_loop(self) -> None:
        next_tick = time.monotonic()
        playing = False
        while not self._stop.is_set():
            now = time.monotonic()
            delay = next_tick - now
            if delay > 0:
                if self._stop.wait(delay):
                    break
            elif delay < -0.5:
                # we were stalled for long (suspended machine, ...): do not try
                # to catch up with a burst. Listeners fall behind by this much.
                if self._running_for() > 5:
                    _warn(f"pcm relay: stalled for {-delay:.1f}s")
                next_tick = now

            out, playing = self._next_chunk(playing, time.monotonic())
            written_at = time.monotonic()
            try:
                self._sink.write(out)
                self._sink.flush()
            except (BrokenPipeError, OSError, ValueError):
                self.sink_failed.set()
                return
            blocked = time.monotonic() - written_at
            if blocked > 0.5 and self._running_for() > 5:
                # the encoder did not take the data: it is stuck or starved
                # (not reported during the first seconds: it is still starting)
                _warn(f"pcm relay: the encoder did not read for {blocked:.1f}s")
            next_tick += self._chunk_seconds


def main() -> int:
    """stdin (raw PCM from the capture) -> stdout (raw PCM for the encoder)."""
    relay = SilenceFiller(sys.stdin.buffer, sys.stdout.buffer)
    relay.start()
    try:
        # leave as soon as either side is gone: the streamer restarts everything
        while relay.alive:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        relay.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
