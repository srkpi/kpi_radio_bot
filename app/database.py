from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

# How long a statement waits for a lock held by another connection before it
# fails with "database is locked" (SQLite's default is only 5 seconds).
SQLITE_BUSY_TIMEOUT_SECONDS = 30

engine = create_async_engine(
    "sqlite+aiosqlite:///radio.db",
    connect_args={"timeout": SQLITE_BUSY_TIMEOUT_SECONDS},
)


@event.listens_for(engine.sync_engine, "connect")
def _configure_sqlite(dbapi_connection, connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        # WAL: readers (e.g. the hourly statistics scan) no longer block writers
        # and writers no longer block readers. Only one writer at a time remains,
        # so a write transaction must still never be held across slow awaits.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_SECONDS * 1000}")
    finally:
        cursor.close()


sessionmaker = async_sessionmaker(engine, expire_on_commit=False, autoflush=True)
