"""Alembic environment: runs the migrations against the database of ``DATABASE_URL``."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import DatabaseSettings, from_env
from app.core.db import models  # noqa: F401  registers the tables in Base.metadata
from app.core.db.base import Base

MIGRATION_LOCK = 7_146_021
"""Any number no other lock in this database uses."""

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def run_offline() -> None:
    """Print the migrations as SQL instead of running them (``--sql``)."""
    context.configure(
        url=from_env(DatabaseSettings).database_url.get_secret_value(),
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_on(connection: Connection) -> None:
    """Run the migrations through an open connection."""
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        # Several containers may start at once: the others wait and find nothing left to do
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
        context.run_migrations()


async def run_online() -> None:
    """Connect to the database and run the migrations."""
    engine = create_async_engine(
        from_env(DatabaseSettings).database_url.get_secret_value(), poolclass=pool.NullPool
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_on)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_offline()
elif (given := config.attributes.get("connection")) is not None:
    # The tests pass a connection to a schema of their own
    run_on(given)
else:
    asyncio.run(run_online())
