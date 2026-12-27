"""Migrations: they keep the data, can be undone, and build exactly the tables of the models."""

import asyncio
import io
import os
import sys
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, make_url, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.schema import CreateSchema

from app.core.db.base import Base
from tests.integration.conftest import alembic_config

INITIAL = "76871d871bd8"
CREATED = datetime(2025, 1, 2, tzinfo=UTC)
UPDATED = datetime(2025, 3, 4, tzinfo=UTC)

type Rows = list[tuple[object, ...]]


@pytest.fixture
async def connection(make_engine: Callable[[str], AsyncEngine]) -> AsyncIterator[AsyncConnection]:
    """A connection to an empty schema; nothing done through it outlives the test."""
    schema = f"test_{uuid4().hex}"
    engine = make_engine(schema)
    async with engine.connect() as connection:
        await connection.execute(CreateSchema(schema))
        yield connection
        await connection.rollback()
    await engine.dispose()


@pytest.fixture
async def empty_database_url(database_url: str) -> AsyncIterator[str]:
    """The URL of a database of its own: the URL cannot name a schema."""
    name = f"test_{uuid4().hex}"
    server = create_async_engine(database_url, isolation_level="AUTOCOMMIT")
    async with server.connect() as connection:
        await connection.execute(text(f"CREATE DATABASE {name}"))
    yield make_url(database_url).set(database=name).render_as_string(hide_password=False)
    async with server.connect() as connection:
        await connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await server.dispose()


async def upgrade(connection: AsyncConnection, revision: str = "head") -> None:
    await connection.run_sync(lambda sync: command.upgrade(alembic_config(sync), revision))


async def downgrade(connection: AsyncConnection, revision: str) -> None:
    await connection.run_sync(lambda sync: command.downgrade(alembic_config(sync), revision))


async def rows(connection: AsyncConnection, query: str) -> Rows:
    return [tuple(row) for row in await connection.execute(text(query))]


async def schema_of(connection: AsyncConnection) -> dict[str, Rows]:
    """Describe the tables with everything on them, names included."""
    schema = await connection.scalar(text("SELECT current_schema()"))
    found = {
        "columns": await rows(
            connection,
            "SELECT table_name, column_name, data_type, character_maximum_length, is_nullable, column_default"
            " FROM information_schema.columns WHERE table_schema = current_schema() ORDER BY 1, 2",
        ),
        "constraints": await rows(
            connection,
            "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE connamespace = current_schema()::regnamespace AND contype <> 'n' ORDER BY 1, 2",
        ),
        "indexes": await rows(
            connection,
            "SELECT tablename, indexname, indexdef FROM pg_indexes"
            " WHERE schemaname = current_schema() ORDER BY 1, 2",
        ),
        "sequences": await rows(
            connection,
            "SELECT sequencename, data_type::text FROM pg_sequences"
            " WHERE schemaname = current_schema() ORDER BY 1",
        ),
    }
    return {
        kind: [
            tuple(value.replace(f"{schema}.", "") if isinstance(value, str) else value for value in row)
            for row in found_rows
            if not str(row[0]).startswith("alembic_version")
        ]
        for kind, found_rows in found.items()
    }


async def add_old_data(connection: AsyncConnection) -> None:
    """Fill the tables of the first revision the way the old application did."""
    for statement in (
        "INSERT INTO users (login, password_hash) VALUES ('max', 'hash1'), ('ann', 'hash2')",
        "INSERT INTO chats (user_id, title, created_at, updated_at)"
        " VALUES (1, 'First', :created, :updated), (1, NULL, :created, :updated),"
        " (2, 'Hers', :created, :updated)",
        "INSERT INTO chat_request (chat_id, promt, response)"
        " VALUES (1, 'q1', 'a1'), (1, 'q2', 'a2'), (3, 'q3', 'a3')",
        "INSERT INTO chat_summary (chat_id, text, last_summarized_id) VALUES (1, 'They talked', 1)",
    ):
        dates = {"created": CREATED, "updated": UPDATED} if ":created" in statement else {}
        await connection.execute(text(statement), dates)


async def assert_data_is_kept(connection: AsyncConnection) -> None:
    assert await rows(connection, "SELECT id, login, password_hash FROM users ORDER BY id") == [
        (1, "max", "hash1"),
        (2, "ann", "hash2"),
    ]
    assert await rows(
        connection, "SELECT id, user_id, title, created_at, updated_at FROM chats ORDER BY id"
    ) == [(1, 1, "First", CREATED, UPDATED), (2, 1, None, CREATED, UPDATED), (3, 2, "Hers", CREATED, UPDATED)]
    assert await rows(connection, "SELECT id, chat_id, prompt, response FROM messages ORDER BY id") == [
        (1, 1, "q1", "a1"),
        (2, 1, "q2", "a2"),
        (3, 3, "q3", "a3"),
    ]
    assert await rows(connection, "SELECT chat_id, text, last_message_id FROM chat_summaries") == [
        (1, "They talked", 1)
    ]


# ---------- the data ----------


async def test_upgrade_keeps_the_data_of_the_old_application(connection: AsyncConnection) -> None:
    await upgrade(connection, INITIAL)
    await add_old_data(connection)

    await upgrade(connection)

    await assert_data_is_kept(connection)


async def test_ids_go_on_after_the_upgrade(connection: AsyncConnection) -> None:
    await upgrade(connection, INITIAL)
    await add_old_data(connection)
    await upgrade(connection)

    added = await connection.scalar(
        text("INSERT INTO messages (chat_id, prompt, response) VALUES (2, 'q4', 'a4') RETURNING id")
    )

    assert added == 4


async def test_downgrade_and_upgrade_again_keep_the_data(connection: AsyncConnection) -> None:
    await upgrade(connection, INITIAL)
    await add_old_data(connection)
    await upgrade(connection)

    await downgrade(connection, INITIAL)

    assert await rows(connection, "SELECT id, chat_id, promt, response FROM chat_request ORDER BY id") == [
        (1, 1, "q1", "a1"),
        (2, 1, "q2", "a2"),
        (3, 3, "q3", "a3"),
    ]
    assert await rows(connection, "SELECT chat_id, text, last_summarized_id FROM chat_summary") == [
        (1, "They talked", 1)
    ]
    await upgrade(connection)
    await assert_data_is_kept(connection)


async def test_deleting_a_user_deletes_everything_of_theirs(connection: AsyncConnection) -> None:
    await upgrade(connection, INITIAL)
    await add_old_data(connection)
    await upgrade(connection)
    await connection.execute(
        text("INSERT INTO answer_slots (user_id, token, expires_at) VALUES (1, 'x', now()), (2, 'y', now())")
    )

    await connection.execute(text("DELETE FROM users WHERE login = 'max'"))

    assert await rows(connection, "SELECT id FROM chats") == [(3,)]
    assert await rows(connection, "SELECT id FROM messages") == [(3,)]
    assert await rows(connection, "SELECT chat_id FROM chat_summaries") == []
    assert await rows(connection, "SELECT user_id FROM answer_slots") == [(2,)]


async def test_message_needs_an_existing_chat(connection: AsyncConnection) -> None:
    await upgrade(connection)

    with pytest.raises(IntegrityError, match="fk_messages_chat_id_chats"):
        await connection.execute(
            text("INSERT INTO messages (chat_id, prompt, response) VALUES (1, 'q', 'a')")
        )


# ---------- the schema ----------


async def test_autogenerate_finds_nothing_to_add_to_the_migrations(connection: AsyncConnection) -> None:
    def differences(sync: Connection) -> list[object]:
        context = MigrationContext.configure(sync, opts={"compare_server_default": True})
        return list(compare_metadata(context, Base.metadata))

    await upgrade(connection)

    assert await connection.run_sync(differences) == []
    await connection.run_sync(lambda sync: command.check(alembic_config(sync)))


async def test_migrations_build_the_same_schema_as_the_models(connection: AsyncConnection) -> None:
    await upgrade(connection)
    migrated = await schema_of(connection)
    schema = f"test_{uuid4().hex}"
    await connection.execute(CreateSchema(schema))
    await connection.execute(text(f"SET LOCAL search_path TO {schema}"))

    await connection.run_sync(Base.metadata.create_all)

    assert migrated["columns"]
    assert migrated == await schema_of(connection)


async def test_downgrade_restores_the_old_schema(connection: AsyncConnection) -> None:
    await upgrade(connection, INITIAL)
    old = await schema_of(connection)
    await upgrade(connection)
    assert await schema_of(connection) != old

    await downgrade(connection, INITIAL)

    assert await schema_of(connection) == old


async def test_downgrade_to_nothing_leaves_no_tables(connection: AsyncConnection) -> None:
    await upgrade(connection)

    await downgrade(connection, "base")

    assert await schema_of(connection) == {"columns": [], "constraints": [], "indexes": [], "sequences": []}


# ---------- the environment ----------


async def test_migrations_connect_to_the_database_of_the_environment(
    empty_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database_url)

    # In a thread: env.py starts an event loop, and the test is already in one
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")

    engine = create_async_engine(empty_database_url)
    async with engine.connect() as connection:
        tables = await rows(connection, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    await engine.dispose()
    assert {name for (name,) in tables} == {*Base.metadata.tables, "alembic_version"}


@pytest.fixture
def printed_sql(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    """The output of ``--sql``; there is no database behind the URL."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/nowhere")
    return io.StringIO()


def test_upgrade_can_be_printed_as_sql(printed_sql: io.StringIO) -> None:
    command.upgrade(Config("alembic.ini", output_buffer=printed_sql), "head", sql=True)

    sql = printed_sql.getvalue()
    assert sql.startswith("BEGIN;")
    assert "CREATE TABLE users" in sql
    assert "ALTER TABLE chat_request RENAME TO messages;" in sql
    assert "INSERT INTO alembic_version (version_num) VALUES ('76871d871bd8')" in sql
    assert sql.rstrip().endswith("COMMIT;")


def test_downgrade_can_be_printed_as_sql(printed_sql: io.StringIO) -> None:
    command.downgrade(Config("alembic.ini", output_buffer=printed_sql), f"head:{INITIAL}", sql=True)

    assert "ALTER TABLE messages RENAME TO chat_request;" in printed_sql.getvalue()


async def test_printed_sql_builds_the_same_schema(
    connection: AsyncConnection, printed_sql: io.StringIO
) -> None:
    await upgrade(connection)
    migrated = await schema_of(connection)
    schema = f"test_{uuid4().hex}"
    await connection.execute(CreateSchema(schema))
    await connection.execute(text(f"SET LOCAL search_path TO {schema}"))

    command.upgrade(Config("alembic.ini", output_buffer=printed_sql), "head", sql=True)
    # Without its own transaction: the one of the test is rolled back
    script = printed_sql.getvalue().replace("BEGIN;", "").replace("COMMIT;", "")
    driver = (await connection.get_raw_connection()).driver_connection
    assert driver is not None
    await driver.execute(script)

    assert await schema_of(connection) == migrated


async def test_servers_that_start_at_once_do_not_disturb_each_other(empty_database_url: str) -> None:
    environment = os.environ | {"DATABASE_URL": empty_database_url}
    servers = [
        await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            "upgrade",
            "head",
            env=environment,
            stderr=asyncio.subprocess.PIPE,
        )
        for _ in range(3)
    ]

    errors = [(await server.communicate())[1].decode(errors="replace") for server in servers]

    assert [server.returncode for server in servers] == [0, 0, 0], errors
