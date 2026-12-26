"""Links between the bot and the statistics website."""

import base64
import hashlib
import hmac
from time import time

from app.bot.models import Listener, Order
from app.bot.repositories.uow import UnitOfWork
from app.settings import settings

# A personal link lets whoever has it see the listener's stats, so it expires
LINK_LIFETIME_SECONDS = 24 * 60 * 60


def website_enabled() -> bool:
    return bool(settings.WEBSITE_URL and settings.WEBSITE_SECRET.get_secret_value())


async def listener_number(uow: UnitOfWork, telegram_id: int) -> int | None:
    """The listener's anonymous number; None if they never ordered anything."""
    listener = await uow.listeners.find_one(Listener.telegram_id == telegram_id)
    if listener is None:
        # Ordered for the first time since the last statistics update
        if not await uow.orders.check_exists(
            Order.ordered_by == telegram_id, Order.order_message_id.is_not(None)
        ):
            return None
        await uow.listeners.add_missing([telegram_id])
        listener = await uow.listeners.find_one(Listener.telegram_id == telegram_id)
    return listener.id


def personal_token(number: int) -> str:
    """`<number>.<expiry>.<signature>`, checked by the website with the same secret."""
    payload = f"{number}.{int(time()) + LINK_LIFETIME_SECONDS}"
    signature = hmac.new(
        settings.WEBSITE_SECRET.get_secret_value().encode(),
        f"me:{payload}".encode(),
        hashlib.sha256,
    ).digest()
    return f"{payload}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"
