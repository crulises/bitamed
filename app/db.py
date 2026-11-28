"""Async SQLAlchemy engine and per-request session."""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings

# hide_parameters keeps bound values out of exception messages and therefore
# out of logs: a failed INSERT would otherwise print the row it was writing.
engine = create_async_engine(
    settings.database_url, pool_pre_ping=True, hide_parameters=True
)
async_session = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """One transaction per request: commit if the handler returns, roll back if
    it raises.

    Rows that must survive a failed request (denied access, failed login) do
    not belong here. They go through app.audit.record_independent, which uses
    its own session, because everything written through this one is discarded
    when the handler raises an HTTPException.
    """
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
