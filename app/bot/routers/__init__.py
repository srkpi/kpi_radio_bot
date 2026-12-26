from aiogram import Router, F
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandStart, ExceptionTypeFilter
from aiogram_dialog.api.exceptions import UnknownIntent, OutdatedIntent

from app.bot.banned_user_exception import BannedFeedbackException, BannedUserException
from app.bot.consts.actions import Actions
from app.bot.routers.confirm import (
    approve_and_whitelist,
    confirm_order,
    decline_order,
    reject_and_blacklist,
    send_to_manual,
)
from app.bot.routers.errors import (
    context_not_found,
    user_feedback_is_banned,
    user_is_banned,
)
from app.bot.routers.fallback import fallback_router
from app.bot.routers.feedback_menu import feedback_menu
from app.bot.routers.help_menu import help_menu
from app.bot.routers.commands import (
    add_block_phrase,
    admin_direct_audio,
    alert,
    auto_moderation_list,
    ban,
    ban_list,
    ban_with_feedback,
    blacklist,
    background_playlist,
    background_playlist_once,
    cancel,
    delete_block_phrase,
    force_playlist_once,
    help_command,
    list_block_phrases,
    list_volume_change_points,
    manual_list,
    merge_ethers,
    not_moderated,
    now_playing,
    play_playlist,
    remove_lists,
    restart,
    send_database,
    send_database_sql,
    send_orders,
    set_temp_volume,
    set_volume,
    shark,
    snow,
    start,
    skip,
    stop,
    holiday,
    close,
    open,
    stop_alert,
    stop_all,
    stop_today,
    traktor,
    unban,
    unholiday,
    force_play,
    force_playlist,
    whitelist,
    add_volume_change_point,
    delete_volume_change_point,
)
from app.bot.routers.main_menu import main_menu
from app.bot.routers.my_stats import my_stats_command
from app.bot.routers.order_menu import order_menu
from app.bot.routers.player_menu import player_menu
from app.bot.routers.schedule_menu import schedule_menu
from app.bot.schemas.confirm import ConfirmOrder
from app.bot.services.feedback import (
    admin_feedback_reply_handler,
    send_reply,
    user_feedback_reply_handler,
)
from app.settings import settings

router = Router()
router.callback_query.register(
    confirm_order, ConfirmOrder.filter(F.action == Actions.confirm)
)
router.callback_query.register(
    decline_order, ConfirmOrder.filter(F.action == Actions.decline)
)
router.callback_query.register(
    approve_and_whitelist, ConfirmOrder.filter(F.action == Actions.whitelist)
)
router.callback_query.register(
    reject_and_blacklist, ConfirmOrder.filter(F.action == Actions.blacklist)
)
router.callback_query.register(
    send_to_manual, ConfirmOrder.filter(F.action == Actions.manual)
)

private_router = Router()
private_router.message.filter(F.chat.type == ChatType.PRIVATE)

private_router.message.register(start, CommandStart())
private_router.message.register(help_command, Command("help"))
# private_router.message.register(my_stats_command, Command("stats"))
private_router.message.register(traktor, Command("traktor"))
private_router.message.register(
    admin_direct_audio,
    (F.audio | F.voice),
)

private_router.message.register(user_feedback_reply_handler, F.reply_to_message)

private_router.error.register(context_not_found, ExceptionTypeFilter(UnknownIntent))

router.message.register(skip, Command("skip"), F.chat.id == settings.ADMINS_CHAT_ID)
router.message.register(cancel, Command("cancel"), F.chat.id == settings.ADMINS_CHAT_ID)
router.message.register(stop, Command("stop"), F.chat.id == settings.ADMINS_CHAT_ID)
router.message.register(
    now_playing, Command("now"), F.chat.id == settings.ADMINS_CHAT_ID
)
router.message.register(
    stop_today, Command("stop_today"), F.chat.id == settings.ADMINS_CHAT_ID
)
router.message.register(
    stop_all, Command("stop_all"), F.chat.id == settings.ADMINS_CHAT_ID
)
router.message.register(
    holiday, Command("holiday"), F.chat.id == settings.ADMINS_CHAT_ID
)
router.message.register(
    unholiday, Command("unholiday"), F.chat.id == settings.ADMINS_CHAT_ID
)

router.message.register(close, Command("close"), F.chat.id == settings.ADMINS_CHAT_ID)
router.message.register(open, Command("open"), F.chat.id == settings.ADMINS_CHAT_ID)

router.message.register(
    set_volume, Command("volume"), F.chat.id == settings.ADMINS_CHAT_ID
)
router.message.register(
    set_temp_volume, Command("temp_volume"), F.chat.id == settings.ADMINS_CHAT_ID
)

router.message.register(alert, Command("alert"), F.chat.id == settings.ADMINS_CHAT_ID)
router.message.register(
    stop_alert, Command("stop_alert"), F.chat.id == settings.ADMINS_CHAT_ID
)

router.message.register(
    send_reply,
    Command("reply"),
    F.chat.id == settings.ADMINS_CHAT_ID,
    F.message_thread_id == settings.ADMINS_MODERATION_THREAD_ID,
    F.text,
)

router.message.register(
    ban,
    Command("ban"),
    F.chat.id == settings.ADMINS_CHAT_ID,
    F.text,
)
router.message.register(
    ban_with_feedback,
    Command("ban_with_feedback"),
    F.chat.id == settings.ADMINS_CHAT_ID,
    F.text,
)
router.message.register(
    unban,
    Command("unban"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    ban_list,
    Command("ban_list"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    send_orders,
    Command("send_orders"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    send_database,
    Command("send_database"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    send_database_sql,
    Command("send_database_sql"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    manual_list,
    Command("manual_list"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    whitelist,
    Command("whitelist"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    blacklist,
    Command("blacklist"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    remove_lists,
    Command("remove_lists"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    auto_moderation_list,
    Command("auto_moderation"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    traktor,
    Command("traktor"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    shark,
    Command("shark"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    snow,
    Command("snow"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    restart,
    Command("restart"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    force_play,
    Command("force_play"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    force_playlist,
    Command("force_playlist"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    force_playlist_once,
    Command("force_playlist_once"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    play_playlist,
    Command("play_playlist"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    background_playlist,
    Command("background_playlist"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    background_playlist_once,
    Command("background_playlist_once"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    add_volume_change_point,
    Command("add_volume_change_point"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    delete_volume_change_point,
    Command("delete_volume_change_point"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    list_volume_change_points,
    Command("list_volume_change_points"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    add_block_phrase,
    Command("add_block_phrase"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    delete_block_phrase,
    Command("delete_block_phrase"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    list_block_phrases,
    Command("list_block_phrases"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    not_moderated,
    Command("not_moderated"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)
router.message.register(
    merge_ethers,
    Command("merge_ethers"),
    F.chat.id == settings.ADMINS_CHAT_ID,
)

router.message.register(
    admin_feedback_reply_handler,
    F.chat.id == settings.ADMINS_CHAT_ID,
    F.reply_to_message,
)

private_router.include_router(main_menu)
private_router.include_router(help_menu)
private_router.include_router(order_menu)
private_router.include_router(schedule_menu)
private_router.include_router(player_menu)
private_router.include_router(feedback_menu)
# last: it only gets what no dialog and no handler above has taken
private_router.include_router(fallback_router)

router.include_router(private_router)

router.error.register(context_not_found, ExceptionTypeFilter(UnknownIntent))
router.error.register(context_not_found, ExceptionTypeFilter(OutdatedIntent))
router.error.register(user_is_banned, ExceptionTypeFilter(BannedUserException))
router.error.register(
    user_feedback_is_banned, ExceptionTypeFilter(BannedFeedbackException)
)
