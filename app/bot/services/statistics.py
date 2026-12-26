import asyncio
import json
import tempfile
import requests

from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from enum import Enum
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession
from typing import Any, Literal, Optional, TypeAlias, Union
from time import perf_counter
from urllib.parse import urljoin

from app.bot.consts.ethers import SCHEDULE
from app.bot.models.banned_user import BannedUser
from app.bot.models.order import Order
from app.bot.repositories.uow import UnitOfWork
from app.settings import settings

STATS_FILE = Path("statistics.json")
# Who ordered what, by anonymous number; served only to the website
LISTENERS_FILE = Path("listeners.json")
HEARTBEAT_TIMEOUT_SECONDS = 10
# Orders are read in batches so the event loop gets control back in between
ORDERS_BATCH_SIZE = 2000

bot_launch_time = datetime.now()
_update_statistics_lock = asyncio.Lock()


class CustomEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, datetime):
            return int(obj.timestamp())

        if isinstance(obj, date):
            return int(obj.toordinal())

        if isinstance(obj, time):
            return obj.hour * 3600 + obj.minute * 60 + obj.second

        if isinstance(obj, Enum):
            return obj.value

        return super().default(obj)


class OrderStates(Enum):
    PLAYED = 1
    QUEUED = 2
    UNDECIDED = 3
    REJECTED = 4
    SKIPPED = 5
    ERROR = 6


class DayStates(Enum):
    CLOSED = 1
    HOLIDAY = 2


async def _fetch_banned_users(uow: UnitOfWork) -> list[tuple[datetime, int]]:
    banned_users = await uow.banned_users.find(BannedUser.is_deleted == False)

    return [(user.timestamp, user.user_id) for user in banned_users]


def _is_playlist_order(order: Order, admins: set[int]) -> bool:
    """
    Queued by an admin command (playlists, force play, the background playlist)
    rather than asked for by a listener. Listeners' orders are always posted to
    the moderation chat, so they have a message id.
    """
    if order.order_message_id is not None:
        return False

    return (
        order.ordered_by == 0
        or order.decided_by == order.ordered_by
        or order.ordered_by in admins
    )


async def _fetch_date_states(
    uow: UnitOfWork,
) -> list[tuple[DayStates, date, Optional[str]]]:
    day_states_formatted = []
    day_states = await uow.day_state.find()

    for day_state in day_states:
        if day_state.is_closed:
            state = DayStates.CLOSED
        elif day_state.is_holiday:
            state = DayStates.HOLIDAY
        else:
            continue

        day_states_formatted.append((state, day_state.state_date, day_state.reason))

    return day_states_formatted


OrderRow: TypeAlias = Union[
    tuple[int, int, OrderStates],
    tuple[int, int, OrderStates, Optional[datetime]],
    tuple[int, int, OrderStates, Optional[datetime], Optional[datetime]],
    tuple[
        int,
        int,
        OrderStates,
        Optional[datetime],
        Optional[datetime],
        Optional[datetime],
    ],
]


@dataclass
class OrderExport:
    songs: list[tuple[str, int, str]] = field(default_factory=list)
    orders: list[OrderRow] = field(default_factory=list)
    # Positions in `orders` of tracks queued by admin commands
    playlist: list[int] = field(default_factory=list)
    # Positions in `orders` decided by automatic moderation
    auto_decided: list[int] = field(default_factory=list)
    # Telegram id of each listener's order (0 for playlist tracks). Never exported.
    owners: list[int] = field(default_factory=list)


async def _fetch_songs_with_orders(uow: UnitOfWork) -> OrderExport:
    song_mapper: dict[str, int] = {}
    export = OrderExport()
    songs_formatted = export.songs
    orders_formatted = export.orders
    admins = set(settings.ADMINS or [])

    # Hydrating every order at once froze the event loop for seconds (more with
    # every order ever made), so go through them in batches
    last_id = 0
    while True:
        batch = await uow.orders.find(
            Order.id > last_id, order=[Order.id.asc()], limit=ORDERS_BATCH_SIZE
        )
        if not batch:
            break

        last_id = batch[-1].id

        for order in batch:
            video_id = order.video_id
            if video_id is None:
                continue

            order_state = OrderStates.ERROR

            if order.confirmed is None:
                order_state = OrderStates.UNDECIDED
            elif not order.confirmed:
                order_state = OrderStates.REJECTED
            elif order.played:
                if order.play_start:
                    order_state = OrderStates.PLAYED
                else:
                    order_state = OrderStates.SKIPPED
            elif order.expected_play_time:
                order_state = OrderStates.QUEUED

            song_id = song_mapper.get(video_id)
            order_title = order.title or ""
            if song_id is None:
                song_id = len(songs_formatted)
                song_mapper[video_id] = song_id
                songs_formatted.append((order_title, order.duration, video_id))
            else:
                songs_formatted[song_id] = (order_title, order.duration, video_id)

            song_data = [
                song_id,
                order.ether_id,
                order_state,
            ]

            if order.decision_timestamp:
                song_data.append(order.decision_timestamp)

                if order.expected_play_time:
                    song_data.append(order.expected_play_time)

                    if order.play_start:
                        song_data.append(order.play_start)

            position = len(orders_formatted)
            is_playlist = _is_playlist_order(order, admins)
            if is_playlist:
                export.playlist.append(position)
            if order.decided_by == 0:
                export.auto_decided.append(position)
            export.owners.append(0 if is_playlist else order.ordered_by)

            orders_formatted.append(tuple(song_data))

        await asyncio.sleep(0)

    return export


async def _fetch_ethers(
    uow: UnitOfWork,
) -> tuple[
    dict[str, Union[tuple[time, time, date], tuple[time, time, date, Literal[1]]]],
    dict[str, str],
]:
    ethers_formatted = {}
    ether_names = {}
    ethers = await uow.ethers.find()

    for ether in ethers:
        ether_names[str(ether.id)] = ether.name
        if ether.cancelled:
            data = (
                ether.start_time,
                ether.end_time,
                ether.ether_date,
                1,
            )
        else:
            data = (
                ether.start_time,
                ether.end_time,
                ether.ether_date,
            )

        ethers_formatted[str(ether.id)] = data

    return ethers_formatted, ether_names


@dataclass
class Owners:
    """Whose each exported order and ban is, by telegram id. Never exported."""

    orders: list[int]
    bans: list[tuple[datetime, int]]


async def _collect_statistics(uow: UnitOfWork) -> tuple[dict, Owners]:
    start_time = perf_counter()

    banned_users = await _fetch_banned_users(uow)
    day_states = await _fetch_date_states(uow)
    export = await _fetch_songs_with_orders(uow)
    ethers, ether_names = await _fetch_ethers(uow)

    end_time = perf_counter()
    duration = end_time - start_time

    statistics = {
        "schema_version": 2,
        "banned_users": [when for when, _ in banned_users],
        "day_states": day_states,
        "songs": export.songs,
        "orders": export.orders,
        "playlist_orders": export.playlist,
        "auto_decided": export.auto_decided,
        "ethers": ethers,
        "ether_names": ether_names,
        "schedule": SCHEDULE,
        "fetch_duration": round(duration, 3),
        "timestamp": datetime.now(),
        "bot_launch_time": bot_launch_time,
    }

    return statistics, Owners(export.owners, banned_users)


async def _number_listeners(
    async_session: async_sessionmaker[AsyncSession], owners: Owners, timestamp: datetime
) -> dict:
    """The website's listener data: anonymous numbers instead of telegram ids."""
    everyone = dict.fromkeys([*owners.orders, *(user for _, user in owners.bans)])
    everyone.pop(0, None)

    # A separate short transaction, so the long read of the statistics never
    # holds SQLite's write lock
    async with async_session() as session, session.begin():
        async with UnitOfWork(session) as uow:
            numbers = await uow.listeners.numbers()
            await uow.listeners.add_missing([t for t in everyone if t not in numbers])
            numbers = await uow.listeners.numbers()

    return {
        # Matches the statistics it belongs to: order_listeners[i] goes with orders[i]
        "timestamp": timestamp,
        "order_listeners": [numbers.get(owner, 0) for owner in owners.orders],
        "bans": [(when, numbers[user]) for when, user in owners.bans],
    }


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}

    with path.open() as f:
        return json.load(f)


def get_statistics() -> dict[str, Any]:
    return _read_json(STATS_FILE)


def get_listeners() -> dict[str, Any]:
    return _read_json(LISTENERS_FILE)


def _write_json(path: Path, data: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile("w", delete=False, dir=".") as tmp:
        json.dump(
            data,
            tmp,
            cls=CustomEncoder,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        tmp.flush()

    Path(tmp.name).replace(path)


async def save_statistics_to_file(data: dict[str, Any], path: Path = STATS_FILE) -> None:
    # Serializing every order ever made takes long and grows with the database,
    # so it must not run on the event loop
    await asyncio.to_thread(_write_json, path, data)


def _send_heartbeat(url: str) -> None:
    try:
        requests.get(url, timeout=HEARTBEAT_TIMEOUT_SECONDS)
    except requests.RequestException as e:
        print(f"Heartbeat request failed: {e}")


async def update_statistics(async_session: async_sessionmaker[AsyncSession]) -> None:
    if _update_statistics_lock.locked():
        return

    print("Collecting statistics")
    async with _update_statistics_lock:
        try:
            async with async_session() as session, session.begin():
                async with UnitOfWork(session) as uow:
                    statistics, owners = await _collect_statistics(uow)

            listeners = await _number_listeners(
                async_session, owners, statistics["timestamp"]
            )
            await save_statistics_to_file(statistics)
            await save_statistics_to_file(listeners, LISTENERS_FILE)
            print("Statistics collected")
            await asyncio.to_thread(
                _send_heartbeat, str(settings.STATISTICS_HEARTBEAT_URL)
            )
        except Exception as e:
            print(e)
            await asyncio.to_thread(
                _send_heartbeat,
                urljoin(str(settings.STATISTICS_HEARTBEAT_URL), "fail"),
            )
