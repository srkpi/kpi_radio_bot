"""The "my stats" button: a link to the listener's private page on the website."""

from aiogram import Bot
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)
from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.kbd import Button

from app.bot.repositories.uow import UnitOfWork
from app.bot.services.website import listener_number, personal_token, website_enabled
from app.settings import settings


async def send_my_stats(bot: Bot, uow: UnitOfWork, user_id: int) -> None:
    if not website_enabled():
        await bot.send_message(user_id, "Статистика поки недоступна.")
        return

    number = await listener_number(uow, user_id)
    if number is None:
        await bot.send_message(
            user_id, "Замов хоча б одну пісню, і тут з’явиться твоя статистика."
        )
        return

    url = f"{settings.WEBSITE_URL.rstrip('/')}/me#t={personal_token(number)}"
    await bot.send_message(
        user_id,
        "📊 Твоя статистика",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Відкрити тут", web_app=WebAppInfo(url=url))],
                [InlineKeyboardButton(text="Відкрити в браузері", url=url)],
            ]
        ),
    )


async def my_stats_command(message: Message, uow: UnitOfWork) -> None:
    await send_my_stats(message.bot, uow, message.from_user.id)


async def my_stats_clicked(
    callback: CallbackQuery, button: Button, manager: DialogManager
) -> None:
    await send_my_stats(
        manager.middleware_data["bot"],
        manager.middleware_data["uow"],
        callback.from_user.id,
    )
