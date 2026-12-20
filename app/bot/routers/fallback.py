from aiogram import F, Router
from aiogram.types import Message
from aiogram_dialog import DialogManager

from app.bot.routers.errors import open_main_menu

fallback_router = Router(name="fallback")


async def no_dialog_fallback(message: Message, dialog_manager: DialogManager):
    """
    A text nobody else took, from a user who has no open dialog at all (the
    stored state is gone): show the main menu instead of staying silent.
    A user in the middle of a dialog is left alone, as before.
    """
    if dialog_manager.has_context():
        return
    await open_main_menu(dialog_manager)


# Must be included after every dialog: a router's handlers see an update only
# when all routers before it have not taken it.
fallback_router.message.register(no_dialog_fallback, F.text, ~F.text.startswith("/"))
