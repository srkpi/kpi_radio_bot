import logging

from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import ErrorEvent
from aiogram_dialog import DialogManager, ShowMode, StartMode

from app.bot.states.main import MainStates

logger = logging.getLogger(__name__)

CALLBACK_NOTICE = "Це меню застаріло, відкриваю головне 🏠"
NOT_RECOGNIZED = "Лишенько, не впізнав тебе! Пропиши, будь ласка, /start"


async def open_main_menu(dialog_manager: DialogManager) -> None:
    """Puts the user on the main menu with a clean dialog stack."""
    await dialog_manager.start(
        MainStates.main,
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.SEND,
    )


async def context_not_found(event: ErrorEvent, dialog_manager: DialogManager):
    """
    The dialog this button or message belongs to is not in the storage any more
    (redis lost it, the bot was reset, it is an old message...).
    Instead of asking the user to type /start, open the main menu for them.
    """
    update = event.update
    callback = update.callback_query
    message = update.message

    try:
        if callback is not None:
            await callback.answer(CALLBACK_NOTICE)
            if callback.message is not None:
                try:
                    await callback.message.delete()
                except TelegramBadRequest:
                    pass  # too old to delete, or already gone
            await open_main_menu(dialog_manager)
        elif message is not None and message.chat.type == ChatType.PRIVATE:
            await open_main_menu(dialog_manager)
        elif message is not None:
            await message.answer(NOT_RECOGNIZED)
    except Exception:
        logger.exception("Could not open the main menu after a lost dialog")
        if message is not None:
            await message.answer(NOT_RECOGNIZED)


async def user_is_banned(event: ErrorEvent):
    await event.update.message.answer(
        "🚫 Ти заблокований і не можеш робити замовлення!"
    )


async def user_feedback_is_banned(event: ErrorEvent):
    await event.update.message.answer(
        "🚫 Ти заблокований і не можеш робити замовлення та писати в зворотний зв'язок!"
    )
