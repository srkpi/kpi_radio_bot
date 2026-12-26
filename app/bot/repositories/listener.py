from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.models import Listener
from app.bot.repositories.base import BaseRepository, retry_on_lock

# SQLite limits the number of parameters in one statement
INSERT_BATCH_SIZE = 500


class ListenerRepository(BaseRepository[Listener]):
    def __init__(self, session: AsyncSession):
        super().__init__(Listener, session)

    @retry_on_lock()
    async def add_missing(self, telegram_ids: list[int]) -> None:
        """Number those who have no number yet, in the order given."""
        for start in range(0, len(telegram_ids), INSERT_BATCH_SIZE):
            batch = telegram_ids[start : start + INSERT_BATCH_SIZE]
            await self._session.execute(
                insert(Listener)
                .values([{"telegram_id": t, "hidden": False} for t in batch])
                .on_conflict_do_nothing(index_elements=[Listener.telegram_id])
            )

    async def numbers(self) -> dict[int, int]:
        rows = await self._session.execute(select(Listener.telegram_id, Listener.id))
        return dict(rows.all())

    async def hidden_numbers(self) -> list[int]:
        rows = await self._session.scalars(
            select(Listener.id).where(Listener.hidden.is_(True)).order_by(Listener.id)
        )
        return list(rows.all())
