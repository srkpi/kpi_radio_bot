import asyncio
import logging
import mpv
import threading
import time

from aiogram import Bot
from datetime import date, datetime, timedelta
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession
from typing import Optional

from app.bot.models import Ether, Order
from app.bot.repositories.uow import UnitOfWork
from app.bot.services.alarm_queue import cleanup_stale_orders
from app.bot.services.song_downloader import (
    delete_song,
    download_song,
    download_telegram_file,
    get_song_path,
    get_telegram_file_key,
    is_downloading,
)
from app.bot.states.alert_state import get_alert_state
from app.database import sessionmaker
from app.settings import settings

logger = logging.getLogger(__name__)

ytdl_opts = "extractor-args=youtube:player_client=android"

# if settings.COOKIES_PATH:
#     ytdl_opts += f",cookies={settings.COOKIES_PATH}"


class MPVPlayer(mpv.MPV):
    def __init__(
        self,
        *extra_mpv_flags,
        log_handler=None,
        start_event_thread=True,
        loglevel=None,
        **extra_mpv_opts,
    ):
        super().__init__(
            *extra_mpv_flags,
            log_handler=log_handler,
            start_event_thread=start_event_thread,
            loglevel=loglevel,
            **extra_mpv_opts,
        )

    def play(self, filename):
        super().play(filename)

    def stop_current(self):
        self.command("playlist-remove", 0)


class DoubleMPVPlayer:
    def __init__(self, physical_player: MPVPlayer, streaming_player: MPVPlayer):
        self.last_play = datetime.now()
        self.is_playing = False
        self.physical_player = physical_player
        self.streaming_player = streaming_player

        self.constant_volume = 100
        self.volume = 100

    def play(self, filename):
        self.is_playing = True
        self.last_play = datetime.now()

        physical_player.volume = self.constant_volume
        streaming_player.volume = self.constant_volume

        self.physical_player.play(filename)
        self.streaming_player.play(filename)

    def stop(self):
        self.is_playing = False
        self.physical_player.stop()
        self.streaming_player.stop()

    def stop_current(self):
        self.is_playing = False
        self.physical_player.stop_current()
        self.streaming_player.stop_current()

    def set_volume(self, volume: int):
        assert 0 <= volume <= 100
        self.volume = volume
        self.constant_volume = volume
        physical_player.volume = volume
        streaming_player.volume = volume

    def set_temp_volume(self, volume: int):
        assert 0 <= volume <= 100
        physical_player.volume = volume
        streaming_player.volume = volume


async def mpv_log_error(component: str, message: str) -> None:
    bot = Bot(token=settings.TOKEN.get_secret_value())
    try:
        await bot.send_message(
            chat_id=settings.ADMINS_CHAT_ID,
            message_thread_id=settings.ADMINS_BUGS_THREAD_ID,
            text=f"🚨 <b>Player Error</b> 🚨\n\n<code>({component}) {message}</code>",
            parse_mode="HTML",
        )
    finally:
        await bot.session.close()


# mpv can repeat the same error hundreds of times in a row (e.g. "Too many events
# queued."). Every report used to start a thread with its own event loop and bot
# session, so the same error is reported at most once per this interval.
MPV_ERROR_REPORT_INTERVAL_SECONDS = 60
_last_error_report: dict[tuple[str, str], float] = {}
_error_report_lock = threading.Lock()


def _should_report_mpv_error(component: str, message: str) -> bool:
    now = time.monotonic()

    with _error_report_lock:
        last = _last_error_report.get((component, message))
        if last is not None and now - last < MPV_ERROR_REPORT_INTERVAL_SECONDS:
            return False

        _last_error_report[(component, message)] = now

        if len(_last_error_report) > 100:
            for key in [
                key
                for key, reported_at in _last_error_report.items()
                if now - reported_at >= MPV_ERROR_REPORT_INTERVAL_SECONDS
            ]:
                del _last_error_report[key]

    return True


def mpv_log(loglevel: str, component: str, message: str) -> None:
    print("[{}] ({}) {}".format(loglevel, component, message))

    if (
        loglevel == "error"
        and component != "ffmpeg"
        and _should_report_mpv_error(component, message)
    ):

        def run():
            try:
                asyncio.run(mpv_log_error(component, message))
            except Exception as e:
                print(f"Could not report the mpv error: {e}")

        threading.Thread(target=run, daemon=True).start()


physical_player = MPVPlayer(
    ytdl=True,
    audio_device="alsa/hw:3,0",
    log_handler=mpv_log,
    input_default_bindings=True,
    video=False,
    cache=False,
    audio_channels="stereo",
    ytdl_raw_options=ytdl_opts,
)

streaming_player = MPVPlayer(
    ytdl=True,
    audio_device="alsa/plughw:CARD=Loopback,DEV=0",
    log_handler=mpv_log,
    input_default_bindings=True,
    video=False,
    cache=False,
    audio_channels="stereo",
    ytdl_raw_options=ytdl_opts,
)

player = DoubleMPVPlayer(physical_player, streaming_player)

announcement_file_path = "music/announcement.mp3"
_last_announcement_played: set[tuple[date, int]] = set()


def _is_announcement_time(
    now: datetime, margin: timedelta = timedelta(minutes=5)
) -> bool:
    # Announcements are currently disabled
    return False

    hour = now.hour

    if not (9 <= hour <= 21):
        return False

    target = now.replace(minute=30, second=0, microsecond=0)

    if target - margin <= now <= target + margin:
        return True

    return False


async def _get_order_play_source(order: Order) -> Optional[str]:
    """
    Return the file path or URL to play for the given order.

    For Telegram file orders (file_id set): returns the local cached path,
    downloading from Telegram first if needed.
    For YouTube orders: returns the local cached path or a YouTube URL.
    """
    if order.file_id:
        key = get_telegram_file_key(order.file_id)
        path = get_song_path(key)
        if path:
            return str(path)

        downloaded = await download_telegram_file(order.file_id)
        if downloaded:
            return str(downloaded)
        print(f"Could not obtain Telegram file for order {order.id}")
        return None
    elif order.video_id:
        path = get_song_path(order.video_id)
        if path:
            return str(path)

        # Always download before playing: mpv's ytdl hook is unreliable for
        # direct YouTube URLs (format extraction can fail), so we never hand
        # it a youtube.com link anymore - we download first and play the
        # local file.
        downloaded = await download_song(order.video_id)
        if downloaded:
            return str(downloaded)

        print(f"Could not download YouTube video {order.video_id} for order {order.id}")
        return None
    return None


_background_tasks: set["asyncio.Task[None]"] = set()


def play_order_in_background(order: Order) -> None:
    """
    Download the order (if needed) and start it without making the caller wait.

    Downloading a song can take a long time. Doing that inside a bot handler keeps
    the user's Redis lock (it expires after 60 seconds) and the handler's database
    transaction open for the whole download. Must be called from the event loop.
    """

    async def run() -> None:
        try:
            source = await _get_order_play_source(order)
            if source:
                player.play(source)
        except Exception:
            logger.exception("Could not start order %s", order.id)

    task = asyncio.get_running_loop().create_task(run())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def get_current_track(
    async_session: async_sessionmaker[AsyncSession],
) -> Optional[str]:
    if await get_alert_state():
        return

    now = datetime.now()
    today = now.date()

    if _is_announcement_time(now):
        key = (today, now.hour)

        if key not in _last_announcement_played:
            _last_announcement_played.add(key)

            return announcement_file_path

    # Songs delayed too long (e.g. by an air-raid alarm) must not be played
    await cleanup_stale_orders(async_session)

    order = await _claim_next_order(async_session, now)
    if order is None:
        return None

    # The song may have to be downloaded first. That is done after the transaction
    # is committed: otherwise the SQLite write lock is held for the whole download
    # and every other writer (orders, moderation, the player) hits "database is
    # locked".
    return await _get_order_play_source(order)


async def _claim_next_order(
    async_session: async_sessionmaker[AsyncSession], now: datetime
) -> Optional[Order]:
    """Pick the next order of the current ether and mark it as started."""
    async with async_session() as session, session.begin():
        async with UnitOfWork(session) as uow:
            ether = await uow.ethers.find_one(
                Ether.ether_date == now.date(),
                Ether.start_time <= now.time(),
                Ether.end_time >= now.time(),
                Ether.cancelled == False,
            )

            if not ether:
                return None

            order = await uow.orders.find_one(
                Order.ether_id == ether.id,
                Order.played == False,
                Order.confirmed == True,
                order=[Order.decision_timestamp.asc()],
            )
            now = datetime.now()

            if not order:
                # Немає підтверджених замовлень — пробуємо взяти наступний
                # трек із фонового плейлиста (ordered_by == 0, див.
                # background_playlist/background_playlist_once) і
                # автоматично підтверджуємо його "від імені системи".
                order = await uow.orders.find_one(
                    Order.ether_id == ether.id,
                    Order.played == False,
                    Order.ordered_by == 0,
                    order=[Order.id.asc()],
                )

                if not order:
                    return None

                order.confirmed = True
                order.decided_by = 0
                order.decision_timestamp = now
                order.expected_play_time = now

            order.play_start = now

            await uow.flush()

    # The session does not expire objects on commit, so the order stays usable
    return order


async def set_latest_track_played(async_session):
    async with async_session() as session, session.begin():
        async with UnitOfWork(session) as uow:
            order = await uow.orders.find_one(
                Order.played == False,
                Order.confirmed == True,
                Order.play_start != None,
                order=[Order.play_start.desc()],
            )
            if not order:
                return

            order.played = True

            # Clean up cached YouTube songs when no longer needed.
            # Telegram files are kept (they were intentionally uploaded).
            if order.video_id:
                video_id = order.video_id
                is_same_song_orders_exists = await uow.orders.check_exists(
                    Order.video_id == video_id,
                    Order.played == False,
                    Order.confirmed == True,
                    Order.expected_play_time
                    >= order.expected_play_time - timedelta(hours=1),
                )

                if not is_same_song_orders_exists and not is_downloading(video_id):
                    delete_song(video_id)


_main_loop: Optional[asyncio.AbstractEventLoop] = None
_end_file_lock = asyncio.Lock()

MARK_PLAYED_ATTEMPTS = 3
MARK_PLAYED_RETRY_DELAY_SECONDS = 1


def set_main_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Register the loop that runs the bot; mpv callbacks hand their work to it."""
    global _main_loop
    _main_loop = loop


async def _mark_latest_track_played() -> bool:
    for attempt in range(1, MARK_PLAYED_ATTEMPTS + 1):
        try:
            await set_latest_track_played(sessionmaker)
            return True
        except Exception:
            logger.exception(
                "Could not mark the finished track as played (attempt %s/%s)",
                attempt,
                MARK_PLAYED_ATTEMPTS,
            )
            if attempt < MARK_PLAYED_ATTEMPTS:
                await asyncio.sleep(MARK_PLAYED_RETRY_DELAY_SECONDS)

    return False


async def _handle_end_file(reason: int) -> None:
    # Serialized: two files can end right after each other
    async with _end_file_lock:
        try:
            marked = await _mark_latest_track_played()

            if reason == 2:  # If stopped
                if datetime.now() > player.last_play + timedelta(seconds=10):
                    player.is_playing = False

                return

            # Never leave the flag set: nothing else would ever reset it and the
            # auto recovery would not start the player again until a restart
            player.is_playing = False

            if not marked:
                # The finished track is still queued, so looking for the next
                # track now would just pick it again. The auto recovery restarts
                # the queue within a minute (worst case the track repeats once,
                # which beats silence until the next restart).
                return

            track = await get_current_track(sessionmaker)
            if track:
                player.play(track)
        except Exception:
            logger.exception("Could not handle the end of a track")
            if reason != 2:
                player.is_playing = False


@physical_player.event_callback("end-file")
def on_end_file(event):
    print("Physical player:", event)

    # This runs on mpv's single event thread. While it is blocked (database,
    # downloading the next song, ...) mpv cannot deliver events and its queue
    # overflows ("Too many events queued."), so only hand the work over here.
    loop = _main_loop
    if loop is None or loop.is_closed():
        logger.error("end-file event received while the event loop is not running")
        return

    asyncio.run_coroutine_threadsafe(_handle_end_file(event.data.reason), loop)


@streaming_player.event_callback("end-file")
def on_end_file_streaming(event):
    print("Streaming player:", event)
