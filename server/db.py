"""Database engine and session handling for RITZZ Core."""
from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    """Base class for every RITZZ table."""


def _build_engine():
    """Create the engine, with the pragmas SQLite needs for concurrent use."""
    if settings.is_sqlite:
        settings.ensure_dirs()
        engine = create_engine(
            settings.database_url,
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(connection, _record):
            """WAL keeps readers working while a collaborator writes."""
            cursor = connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=10000")
            cursor.close()

        return engine
    return create_engine(settings.database_url, pool_pre_ping=True, future=True)


engine = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """FastAPI dependency that hands out one session per request."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def init_database() -> None:
    """Create any missing tables; existing rows are left untouched."""
    from . import models  # noqa: F401  (import registers the mappings)

    settings.ensure_dirs()
    Base.metadata.create_all(engine)
