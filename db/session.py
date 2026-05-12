"""
db/session.py — Async SQLAlchemy session factory and database init.

Provides get_session() async context manager and init_db() to create tables.
"""

import os
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

from db.models import Base

# Database file path — resolved relative to project root
_DB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "db")
_DB_PATH = os.path.join(_DB_DIR, "jobs.db")
_DB_URL = f"sqlite+aiosqlite:///{_DB_PATH}"

engine = create_async_engine(_DB_URL, echo=False, future=True)

async_session_factory = sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False
)


async def init_db():
    """Create all tables if they don't exist."""
    os.makedirs(_DB_DIR, exist_ok=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@asynccontextmanager
async def get_session():
    """Yield an async session, auto-commit on success, rollback on error."""
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def close_db():
    """Dispose of the engine connection pool."""
    await engine.dispose()
