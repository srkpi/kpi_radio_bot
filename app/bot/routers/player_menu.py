import html
from datetime import date, datetime, time, timedelta

from aiogram_dialog import Dialog, StartMode, Window, DialogManager
from aiogram_dialog.widgets.kbd import Start, Button, Group, Row
from aiogram_dialog.widgets.text import Jinja, Const

from app.bot.consts.other import AVERAGE_SONG_SWITCH_DELAY
from app.settings import settings
from app.bot.models import Order
from app.bot.models.ether import Ether
from app.bot.repositories.uow import UnitOfWork
from app.bot.states.main import MainStates
from app.bot.states.player import PlayerStates

from aiogram.types import CallbackQuery

from sqlalchemy.orm import selectinload


async def next_day_handler(
    callback: CallbackQuery, button: Button, dialog_manager: DialogManager
):
    selected_date = dialog_manager.dialog_data.get("selected_date")
    if selected_date:
        selected_date = datetime.fromisoformat(selected_date).date()
    else:
        selected_date = datetime.now().date()

    dialog_manager.dialog_data["selected_date"] = (
        selected_date + timedelta(days=1)
    ).isoformat()

    await dialog_manager.update(dialog_manager.dialog_data)


async def prev_day_handler(
    callback: CallbackQuery, button: Button, dialog_manager: DialogManager
):
    selected_date = dialog_manager.dialog_data.get("selected_date")
    if selected_date:
        selected_date = datetime.fromisoformat(selected_date).date()
    else:
        selected_date = datetime.now().date()

    dialog_manager.dialog_data["selected_date"] = (
        selected_date - timedelta(days=1)
    ).isoformat()

    await dialog_manager.update(dialog_manager.dialog_data)


async def today_handler(
    callback: CallbackQuery, button: Button, dialog_manager: DialogManager
):
    await dialog_manager.update({"selected_date": datetime.now().date().isoformat()})


async def select_ether_handler(
    callback: CallbackQuery, button: Button, dialog_manager: DialogManager
):
    idx = int(button.widget_id.split("_")[-1])
    dialog_manager.dialog_data["selected_ether_idx"] = idx
    await dialog_manager.update(dialog_manager.dialog_data)


def _format_track_link(order: Order | None, fallback: str = "відсутній") -> str:
    """
    Return an HTML representation for an order in the 'now playing' header.
    YouTube orders get a hyperlink; file orders show the filename with 📁 prefix.
    """
    if order is None:
        return fallback

    safe_title = html.escape(order.title or "—")
    if order.video_id:
        return (
            f'<a href="https://youtube.com/watch?v={order.video_id}">{safe_title}</a>'
        )

    return f"📁 {safe_title}"


def is_on_moderation(order: Order) -> bool:
    """
    An order that a moderator has not decided on yet.

    Such orders are stored with confirmed=False (the column is never NULL) and no
    decision. Background playlist tracks (ordered_by == 0) look the same, but
    nobody ordered them: they only play when the queue is empty, so they must not
    take time from real orders.
    """
    return (
        not order.confirmed
        and order.decision_timestamp is None
        and order.ordered_by != 0
    )


def get_playing_order(orders: list[Order]) -> Order | None:
    """The song that is on air in this list of orders: the last one that started."""
    started = [o for o in orders if o.confirmed and not o.played and o.play_start]

    return max(started, key=lambda o: o.play_start, default=None)


async def get_ethers_info(
    uow: UnitOfWork,
    current_order: Order | None,
    selected_date: date,
    selected_ether_idx: int,
    end_after: time | None = None,
) -> tuple[str, list[dict[str, str]] | None]:
    filters = [
        Ether.ether_date == selected_date,
        Ether.cancelled == False,
    ]
    if end_after:
        filters.append(Ether.end_time > end_after)

    now = datetime.now()
    ethers = await uow.ethers.find(
        *filters,
        options=[selectinload(Ether.orders)],
        order=[Ether.start_time.asc()],
    )

    ether_buttons = None
    if (
        len(ethers) == 2
        and ethers[0].name == "Ранково-денний етер"
        and ethers[1].name == "Вечірній етер"
    ):
        ethers_to_show = [ethers[selected_ether_idx]]
        ether_buttons = []
        for i in range(2):
            label = f"[ {i+1} ]" if i == selected_ether_idx else f"{i+1}"
            ether_buttons.append({"label": label, "id": f"ether_{i}"})
    else:
        ethers_to_show = ethers

    ethers_info = ""
    ethers_data = []

    for ether in ethers_to_show:
        name_to_show = ether.name
        is_admin_order = False

        orders_string = ""
        orders = [
            order for order in ether.orders if order.expected_play_time is not None
        ]
        orders.sort(key=lambda x: x.expected_play_time)
        for order in orders:
            if order.confirmed and (not order.played or order.play_start):
                if settings.ADMINS and order.ordered_by in settings.ADMINS:
                    is_admin_order = True

                safe_title = html.escape(order.title or "—")
                if order.video_id:
                    title_link = f'<a href="https://youtube.com/watch?v={order.video_id}">{safe_title}</a>'
                else:
                    # File order — display filename (not a broken YouTube link).
                    title_link = f"📁 {safe_title}"

                icon = ">" if current_order and order.id == current_order.id else "•"
                orders_string += f"{icon} {order.expected_play_time.strftime('%H:%M')} - {title_link}\n"

        today = now.date()
        if ether.ether_date < today or (
            ether.ether_date == today and ether.end_time < now.time()
        ):
            free_time = 0
        else:
            calculate_duration_orders = [
                order
                for order in ether.orders
                if not order.played and (order.confirmed or is_on_moderation(order))
            ]

            start_dt = datetime.combine(ether.ether_date, ether.start_time)
            end_dt = datetime.combine(ether.ether_date, ether.end_time)
            play_delay = AVERAGE_SONG_SWITCH_DELAY * len(calculate_duration_orders)

            if now > start_dt and now < end_dt:
                # Looked up among this ether's own orders: the globally newest
                # started order may belong to another ether (or be a leftover)
                playing_order = get_playing_order(calculate_duration_orders)

                time_taken = 0
                for order in calculate_duration_orders:
                    if order is playing_order:
                        # Only what is left of it still takes ether time. It used
                        # to count what was already played, so a song that had
                        # just started counted ~0 and the free time was too high,
                        # then it dropped twice as fast as the clock.
                        elapsed = (now - order.play_start).total_seconds()
                        time_taken += min(max(order.duration - elapsed, 0), order.duration)
                    else:
                        time_taken += order.duration

                free_time = max(
                    (end_dt - now).total_seconds() - time_taken - play_delay, 0
                )
            else:
                time_taken = sum(order.duration for order in calculate_duration_orders)
                free_time = max(
                    (end_dt - start_dt).total_seconds() - time_taken - play_delay, 0
                )

        if not orders_string:
            continue

        if not is_admin_order:
            if name_to_show == "Подкасти (денні)":
                name_to_show = "Третя перерва"
            elif name_to_show == "Подкасти (вечірні)":
                name_to_show = "Вечірній етер"

        if len(ethers_data):
            last_ether = ethers_data[-1]
            if last_ether["name"] == name_to_show:
                last_ether["end"] = ether.end_time
                last_ether["orders_str"] += orders_string
                last_ether["free_time"] += free_time
                continue

        ethers_data.append(
            {
                "name": name_to_show,
                "start": ether.start_time,
                "end": ether.end_time,
                "orders_str": orders_string,
                "free_time": free_time,
            }
        )

    for ether_data in ethers_data:
        start = ether_data["start"].strftime("%H:%M")
        end = ether_data["end"].strftime("%H:%M")

        free_time = int(ether_data["free_time"])
        if free_time > 0:
            hours = free_time // 3600
            minutes = (free_time % 3600) // 60
            seconds = free_time % 60

            if hours > 0:
                free_time_label = f", ⌛ {hours:02d}:{minutes:02d}:{seconds:02d}"
            else:
                free_time_label = f", ⌛ {minutes:02d}:{seconds:02d}"
        else:
            free_time_label = ""

        name = ether_data["name"]
        orders = ether_data["orders_str"]

        ethers_info += f"\n{name} ({start}-{end}{free_time_label}):\n" f"{orders}"

    if not ethers_info:
        ethers_info = "\nЧерга порожня!"

    return ethers_info, ether_buttons


async def get_data(dialog_manager: DialogManager, **kwargs):
    uow: UnitOfWork = dialog_manager.middleware_data["uow"]

    now = datetime.now()
    today = now.date()
    selected_date = dialog_manager.dialog_data.get("selected_date")
    if selected_date:
        selected_date = datetime.fromisoformat(selected_date).date()
    else:
        selected_date = today

    previous_order = current_order = next_order = None

    if today == selected_date:
        previous_order = await uow.orders.find_one(
            Order.played == True,
            Order.play_start != None,
            order=[Order.play_start.desc()],
        )

        current_order = await uow.orders.find_one(
            Order.played == False,
            Order.play_start != None,
            order=[Order.play_start.desc()],
        )

        next_order = await uow.orders.find_one(
            Order.played == False,
            Order.play_start == None,
            Order.expected_play_time > datetime.now() - timedelta(hours=1),
            order=[Order.expected_play_time.asc()],
        )

    selected_ether_idx = dialog_manager.dialog_data.get("selected_ether_idx", 0)
    ethers_info, ether_buttons = await get_ethers_info(
        uow, current_order, selected_date, selected_ether_idx
    )
    if not ether_buttons:
        dialog_manager.dialog_data.pop("selected_ether_idx", None)

    if selected_date != today:
        formatted_date = selected_date.strftime("%d.%m")
        header = "Історія треків за " + formatted_date
    else:
        previous_track = _format_track_link(previous_order, fallback="відсутній")
        current_track = _format_track_link(current_order, fallback="нічого")
        next_track = _format_track_link(next_order, fallback="відсутній")

        header = (
            f"⏮ Попередній трек: {previous_track}\n"
            f"▶️ Зараз грає: {current_track}\n"
            f"⏭ Наступний трек: {next_track}"
        )

    return {
        "header": header,
        "ethers": ethers_info,
        "selected_date": selected_date.isoformat(),
        "today": today.isoformat(),
        "ether_buttons": ether_buttons,
    }


player_menu = Dialog(
    Window(
        Jinja("{{ header|safe }}\n{{ ethers|safe }}"),
        Row(
            *[
                Button(
                    Jinja("{{ ether_buttons[0]['label'] if ether_buttons else '' }}"),
                    id="ether_0",
                    when=lambda data, widget, manager: data.get("ether_buttons"),
                    on_click=select_ether_handler,
                ),
                Button(
                    Jinja("{{ ether_buttons[1]['label'] if ether_buttons else '' }}"),
                    id="ether_1",
                    when=lambda data, widget, manager: data.get("ether_buttons"),
                    on_click=select_ether_handler,
                ),
            ]
        ),
        Group(
            Button(
                Const("<----"),
                id="prev_day",
                when=lambda data, widget, manager: data["today"] is None
                or datetime.fromisoformat(data["selected_date"]).date()
                > datetime.fromisoformat(data["today"]).date() - timedelta(days=4),
                on_click=prev_day_handler,
            ),
            Button(
                Const("----->"),
                id="next_day",
                when=lambda data, widget, manager: data["today"] is None
                or datetime.fromisoformat(data["selected_date"]).date()
                < datetime.fromisoformat(data["today"]).date() + timedelta(days=4),
                on_click=next_day_handler,
            ),
            width=2,
        ),
        Button(
            Const("Сьогодні"),
            id="today",
            when=lambda data, widget, manager: data["selected_date"] != data["today"],
            on_click=today_handler,
        ),
        Start(
            Const("Назад"),
            id="__main__",
            state=MainStates.main,
            mode=StartMode.RESET_STACK,
        ),
        getter=get_data,
        state=PlayerStates.now_playing,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
)
