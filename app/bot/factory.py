import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import DefaultKeyBuilder, StorageKey
from aiogram.fsm.storage.redis import RedisStorage, RedisEventIsolation
from aiogram_dialog import setup_dialogs
from redis.asyncio.lock import Lock
from redis.exceptions import LockError

from app.bot.middlewares.database import DatabaseMiddleware
from app.bot.models import Base
from app.bot.player.mpv_player import player, get_current_track, set_main_loop
from app.bot.player.streamer import ffmpeg_streamer
from app.bot.routers import router
from app.bot.scheduler import Scheduler
from app.bot.services.statistics import update_statistics
from app.bot.services.song_downloader import (
    ensure_queue_worker,
    set_bot_instance,
)
from app.bot.services.volume_changer import VolumeChanger
from app.database import sessionmaker, engine
from app.redis import redis_connection
from app.settings import settings


logger = logging.getLogger(__name__)


class TolerantRedisEventIsolation(RedisEventIsolation):
    """
    RedisEventIsolation whose lock may expire without failing the update.

    aiogram's lock has a 60 s TTL. When a handler runs longer, the key expires and
    releasing it raises "Cannot release a lock that's no longer owned" although
    the update has long been handled; that produced the "Error Alert" messages.
    """

    @asynccontextmanager
    async def lock(self, key: StorageKey) -> AsyncGenerator[None, None]:
        redis_key = self.key_builder.build(key, "lock")
        redis_lock = self.redis.lock(name=redis_key, **self.lock_kwargs, lock_class=Lock)

        await redis_lock.acquire()
        try:
            yield None
        finally:
            try:
                await redis_lock.release()
            except LockError:
                logger.warning(
                    "Handler held the isolation lock %s longer than its timeout", redis_key
                )


async def start_current_ether():
    track = await get_current_track(sessionmaker)
    if track:
        player.play(track)


_startup_tasks: set["asyncio.Task[None]"] = set()


async def finish_startup(bot: Bot) -> None:
    """
    The part of the startup that has to wait for something (the streamer, the
    statistics, downloading the current song) but not the rest of the bot.

    uvicorn starts listening only after the lifespan startup is finished, so
    everything done in on_startup delays the first answer on the port, which is
    what a deploy waits for. Downloading the current song alone can take minutes
    on a Raspberry Pi.
    """
    try:
        await asyncio.sleep(10)

        try:
            await update_statistics(sessionmaker)
        except Exception as e:
            print(e)

        await start_current_ether()
        await bot.send_message(
            chat_id=settings.ADMINS_CHAT_ID,
            message_thread_id=settings.ADMINS_STREAM_THREAD_ID,
            text=f"Я запустився 🚀🤖⚡️\n\nТранслюю аудіо на: {settings.BASE_URL}stream",
        )
    except Exception:
        logger.exception("Finishing the startup failed")


async def on_startup(bot: Bot) -> None:
    set_main_loop(asyncio.get_running_loop())

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    set_bot_instance(bot)
    ensure_queue_worker()

    await VolumeChanger.load_volume_points_by_session(sessionmaker)
    VolumeChanger.check_and_set_nearest_volume()

    scheduler = Scheduler(bot, sessionmaker)
    await scheduler.start()

    if (await bot.get_webhook_info()).url != settings.WEBHOOK_URL:
        await bot.delete_webhook(drop_pending_updates=True)
        await bot.set_webhook(
            f"{settings.WEBHOOK_URL}",
            secret_token=settings.TELEGRAM_SECRET.get_secret_value(),
        )

    await ffmpeg_streamer.start()

    task = asyncio.create_task(finish_startup(bot))
    _startup_tasks.add(task)
    task.add_done_callback(_startup_tasks.discard)


async def on_shutdown(bot: Bot) -> None:
    await ffmpeg_streamer.stop()
    try:
        await bot.delete_webhook()
    finally:
        await bot.session.close()


def create_dispatcher() -> Dispatcher:
    key_builder = DefaultKeyBuilder(with_destiny=True)
    storage = RedisStorage(redis_connection, key_builder)
    events_isolation = TolerantRedisEventIsolation(redis_connection, key_builder)

    dispatcher = Dispatcher(storage=storage, events_isolation=events_isolation)

    dispatcher.startup.register(on_startup)
    dispatcher.shutdown.register(on_shutdown)
    dispatcher.update.middleware(DatabaseMiddleware(sessionmaker))
    setup_dialogs(dispatcher)

    dispatcher.include_router(router)

    return dispatcher


def create_bot(token: str) -> Bot:
    return Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
