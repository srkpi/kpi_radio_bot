from sqlalchemy.orm import Mapped, mapped_column

from app.bot.models.base import Base


class Listener(Base):
    """
    The anonymous number the website shows instead of a Telegram account.

    The id is the number: given once, in the order people first used the radio,
    and never reused. Only this table links it to a telegram_id, and the table
    never leaves this database.
    """

    __tablename__ = "listeners"

    telegram_id: Mapped[int] = mapped_column(unique=True, index=True)
    # Set from the website: don't show this listener's page to others
    hidden: Mapped[bool] = mapped_column(default=False)
