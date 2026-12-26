"""Listener data for the statistics website only (never public)."""

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.bot.models import Listener
from app.bot.repositories.uow import UnitOfWork
from app.bot.services.statistics import get_listeners
from app.bot.services.website import listener_number
from app.database import sessionmaker
from app.settings import settings


def require_website(authorization: str = Header(default="")) -> None:
    secret = settings.WEBSITE_SECRET.get_secret_value()
    if not secret:
        raise HTTPException(status_code=404)
    if not hmac.compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(status_code=401)


listeners_router = APIRouter(
    prefix="/listeners", tags=["Listeners"], dependencies=[Depends(require_website)]
)


class TelegramUser(BaseModel):
    telegram_id: int


class Visibility(BaseModel):
    hidden: bool


@listeners_router.get("")
async def get_listeners_route() -> JSONResponse:
    listeners = get_listeners()
    if not listeners:
        raise HTTPException(status_code=404, detail="No listener data yet")

    # Read fresh, so hiding a page takes effect immediately
    async with sessionmaker() as session, session.begin():
        async with UnitOfWork(session) as uow:
            listeners["hidden"] = await uow.listeners.hidden_numbers()

    return JSONResponse(listeners)


@listeners_router.post("/resolve")
async def resolve_route(user: TelegramUser) -> dict[str, int]:
    """For the Telegram Mini App: the website has verified who is asking."""
    async with sessionmaker() as session, session.begin():
        async with UnitOfWork(session) as uow:
            number = await listener_number(uow, user.telegram_id)

    if number is None:
        raise HTTPException(status_code=404, detail="No orders yet")

    return {"listener": number}


@listeners_router.post("/{number}/visibility")
async def visibility_route(number: int, visibility: Visibility) -> dict[str, bool]:
    async with sessionmaker() as session, session.begin():
        async with UnitOfWork(session) as uow:
            listener = await uow.listeners.find_one(Listener.id == number)
            if listener is None:
                raise HTTPException(status_code=404)
            listener.hidden = visibility.hidden

    return {"hidden": visibility.hidden}
