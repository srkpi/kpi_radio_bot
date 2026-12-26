import asyncio
import logging
import socket

import aiohttp
import ngrok
import requests
from datetime import datetime

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommandScopeAllPrivateChats, BotCommandScopeChat
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import AnyUrl

from app.api.routes.alert import alert_router, sync_alert_state_on_startup
from app.api.routes.index import index_router
from app.api.routes.listeners import listeners_router
from app.api.routes.stream import stream_router
from app.api.routes.webhook import webhook_router
from app.api.routes.statistics import statistics_router
from app.api.exception_handler import exception_handler
from app.api.stubs import BotStub, DispatcherStub, SecretStub
from app.bot.consts.commands import ADMIN_COMMANDS, STATS_COMMAND, USER_COMMANDS
from app.bot.services.website import website_enabled
from app.settings import settings

logger = logging.getLogger(__name__)

TUNNEL_CHECK_INTERVAL_SECONDS = 30
APP_PORT = 8000


def ensure_port_is_free(port: int = APP_PORT, host: str = "127.0.0.1") -> None:
    """Fail fast if another instance already listens on the port.

    uvicorn binds its socket only AFTER the lifespan startup finished, so a second
    instance would first steal the Telegram webhook and the icecast mount and only
    then die with "address already in use".
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            raise RuntimeError(
                f"Port {port} is already in use: another bot instance is probably "
                f"still running. Find it with: ss -ltnp 'sport = :{port}'"
            ) from exc


async def update_admins(bot: Bot) -> None:
    admins_ids: list[int] = []
    admins = await bot.get_chat_administrators(chat_id=settings.ADMINS_CHAT_ID)

    for admin in admins:
        admins_ids.append(admin.user.id)

    settings.ADMINS = admins_ids


async def upate_commands(bot: Bot) -> None:
    user_commands = USER_COMMANDS # + ([STATS_COMMAND] if website_enabled() else [])
    await bot.set_my_commands(
        commands=user_commands, scope=BotCommandScopeAllPrivateChats()
    )
    await bot.set_my_commands(
        commands=ADMIN_COMMANDS,
        scope=BotCommandScopeChat(chat_id=settings.ADMINS_CHAT_ID),
    )


def update_monitor_url() -> None:
    if settings.UPTIME_MONITOR_ID.get_secret_value():
        url = f"https://uptime.betterstack.com/api/v2/monitors/{settings.UPTIME_MONITOR_ID.get_secret_value()}"
        headers = {
            "Authorization": f"Bearer {settings.UPTIME_API_TOKEN.get_secret_value()}",
            "Content_Type": "application/json",
        }
        payload = {"url": str(settings.BASE_URL)}

        requests.request("PATCH", url, headers=headers, json=payload, timeout=10)


def get_clean_ngrok_tokens() -> list[str]:
    raw = settings.NGROK_AUTHTOKEN.get_secret_value()
    tokens = [token.strip() for token in raw.split(",") if token.strip()]

    if not tokens:
        raise ValueError("No NGROK_AUTHTOKEN provided")

    return tokens


def get_days_in_month(dt: datetime) -> int:
    next_month = datetime(dt.year + (dt.month // 12), (dt.month % 12) + 1, 1)
    return (next_month - datetime(dt.year, dt.month, 1)).days


def pick_token_by_date(
    tokens: list[str], now: datetime | None = None
) -> tuple[str, int]:
    now = now or datetime.now()
    if len(tokens) == 1:
        return tokens[0], 0

    days_in_month = get_days_in_month(now)
    index = min(len(tokens) - 1, (now.day - 1) * len(tokens) // days_in_month)

    return tokens[index], index


async def tunnel_watchdog(app: FastAPI, bot: Bot, token: str) -> None:
    """Re-open the ngrok tunnel (and re-set the webhook) if it goes offline."""
    while True:
        await asyncio.sleep(TUNNEL_CHECK_INTERVAL_SECONDS)
        try:
            current = str(settings.BASE_URL).rstrip("/")
            alive = [listener.url().rstrip("/") for listener in await ngrok.get_listeners()]
            if current in alive:
                continue

            logger.warning("ngrok tunnel %s is offline, reopening it", current)
            ngrok.set_auth_token(token)
            listener = await ngrok.connect(8000)
            app.state.ngrok_listener = listener
            settings.BASE_URL = AnyUrl(listener.url())

            await bot.set_webhook(
                settings.WEBHOOK_URL,
                secret_token=settings.TELEGRAM_SECRET.get_secret_value(),
            )
            logger.info("ngrok tunnel reopened: %s", settings.BASE_URL)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("ngrok watchdog failed, will retry")


def create_app(bot: Bot, dispatcher: Dispatcher, webhook_secret: str) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ensure_port_is_free()

        use_ngrok = settings.DOMAIN_URL is None
        token = ""

        if use_ngrok:
            tokens = get_clean_ngrok_tokens()
            token, index = pick_token_by_date(tokens)
            print(f"Using NGROK token #{index + 1} of {len(tokens)}")

            ngrok.set_auth_token(token)
            tunnel = await ngrok.connect(8000)
            # Keep a strong reference: the listener must live as long as the app
            app.state.ngrok_listener = tunnel
            settings.BASE_URL = AnyUrl(tunnel.url())
            logger.info("ngrok tunnel is up: %s", settings.BASE_URL)
        else:
            # Own domain: a reverse proxy (e.g. Caddy) forwards it to this app
            settings.BASE_URL = AnyUrl(settings.DOMAIN_URL)
            logger.info("Using own domain, ngrok is disabled: %s", settings.BASE_URL)

        alarm_token = settings.UKRAINEALARM_TOKEN.get_secret_value()
        if alarm_token:
            async with aiohttp.ClientSession(
                headers={
                    "Authorization": settings.UKRAINEALARM_TOKEN.get_secret_value()
                }
            ) as session:
                await session.post(
                    "https://api.ukrainealarm.com/api/v3/webhook",
                    json={"webHookUrl": f"{settings.BASE_URL}alert"},
                )

        await sync_alert_state_on_startup()
        await dispatcher.emit_startup(**workflow_data)

        await update_admins(bot)
        await upate_commands(bot)
        update_monitor_url()

        watchdog = (
            asyncio.create_task(tunnel_watchdog(app, bot, token)) if use_ngrok else None
        )

        yield

        if watchdog:
            watchdog.cancel()
        try:
            await dispatcher.emit_shutdown(**workflow_data)
        finally:
            if use_ngrok:
                await ngrok.disconnect()

    app = FastAPI(lifespan=lifespan)

    app.dependency_overrides.update(
        {
            BotStub: lambda: bot,
            DispatcherStub: lambda: dispatcher,
            SecretStub: lambda: webhook_secret,
        }
    )

    async def async_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        return await exception_handler(request, exc, bot)

    app.add_exception_handler(Exception, async_exception_handler)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(index_router)
    app.include_router(webhook_router)
    app.include_router(alert_router)
    app.include_router(stream_router)
    app.include_router(statistics_router)
    app.include_router(listeners_router)

    workflow_data = {
        "app": app,
        "dispatcher": dispatcher,
        "bot": bot,
        **dispatcher.workflow_data,
    }

    return app
