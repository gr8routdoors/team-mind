"""
How the SQLite store uses its connection: the vector extension, and sharing the file
with other programs.

SPEC-001 / STORY-002: SQLite Embedded Storage Engine
"""

import sqlite3
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Any

import pytest
from stored import NOTHING, count_parts, keep_text, read_records, run_sql, save_record

from team_mind_mcp.storage import StorageAdapter


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[sqlite3.Connection]:
    """Every connection to a database that is opened during the test."""
    opened: list[sqlite3.Connection] = []
    connect = sqlite3.connect

    def connect_and_remember(*args: Any, **options: Any) -> sqlite3.Connection:
        opened.append(connect(*args, **options))
        return opened[-1]

    monkeypatch.setattr(sqlite3, "connect", connect_and_remember)
    return opened


@pytest.fixture
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a storage that is opened from now on fail where it would wait."""
    monkeypatch.setattr(
        "team_mind_mcp.storage.sqlite.setup._SECONDS_TO_WAIT_FOR_LOCK", 0
    )


@pytest.fixture
def other_program(storage: StorageAdapter) -> Iterator[sqlite3.Connection]:
    """Another program's connection to the same database. It never waits."""
    with closing(sqlite3.connect(storage.db_path, timeout=0)) as connection:
        connection.isolation_level = None
        yield connection


# --- The vector extension ---


async def test_without_the_vector_extension_nothing_is_opened(
    monkeypatch: pytest.MonkeyPatch, connections: list[sqlite3.Connection]
) -> None:
    """AC-002: Vector Extension Required"""

    # Given an installation in which sqlite-vec can't be loaded
    def fail(_: sqlite3.Connection) -> None:
        raise ImportError("no such module")

    monkeypatch.setattr("sqlite_vec.load", fail)
    storage = StorageAdapter(":memory:")

    # When a storage is opened, then the error names what is missing
    with pytest.raises(RuntimeError, match="failed to load sqlite-vec: no such module"):
        storage.initialize()

    # And it has no connection left
    with pytest.raises(RuntimeError, match="not initialized"):
        await storage.sent_texts_at("note://1")
    [connection] = connections
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


# --- Waiting for other programs ---


def test_a_storage_waits_ten_seconds_for_its_turn_to_write(
    connections: list[sqlite3.Connection],
) -> None:
    # Given an open storage
    with closing(StorageAdapter(":memory:")) as storage:
        storage.initialize()
        [connection] = connections

        # When its connection is asked how long it waits for the write lock
        [[milliseconds]] = connection.execute("PRAGMA busy_timeout")

    # Then another program has the time to store a large document
    assert milliseconds == 10_000


def test_other_writers_wait_from_the_start_of_a_block(
    storage: StorageAdapter, other_program: sqlite3.Connection
) -> None:
    # Given a block that has written nothing yet
    # When another program wants to write, then it is not its turn
    with (
        storage.transaction(),
        pytest.raises(sqlite3.OperationalError, match="locked"),
    ):
        other_program.execute("BEGIN IMMEDIATE")

    # And after the block it is
    other_program.execute("BEGIN IMMEDIATE")


async def test_others_can_read_during_a_large_block(
    storage: StorageAdapter, other_program: sqlite3.Connection
) -> None:
    # Given a block that writes more than SQLite keeps in memory by itself
    with storage.transaction():
        await save_record(storage, metadata={"text": "x" * 5_000_000})

        # When another program reads, then it sees what was there before
        [[count]] = other_program.execute("SELECT COUNT(*) FROM documents")
        assert count == 0


@pytest.mark.usefixtures("no_waiting")
async def test_a_source_with_no_sent_text_needs_no_turn_to_write(
    storage: StorageAdapter, other_program: sqlite3.Connection
) -> None:
    # Given a stored source, and another program that is writing
    await save_record(storage, "note://1")
    other_program.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        await save_record(storage, "note://2")

    # When the pipeline drops the text that might have been sent in for the source
    # Then there is nothing to drop, so nothing to wait for
    await keep_text(storage, "note://1", "notes", None)


@pytest.mark.usefixtures("no_waiting")
async def test_a_database_opens_while_another_program_writes(
    storage: StorageAdapter, other_program: sqlite3.Connection
) -> None:
    # Given a database without records, and a program that is writing to it
    other_program.execute("BEGIN IMMEDIATE")

    # When it is opened once more, then it doesn't have to wait for that program
    with closing(StorageAdapter(storage.db_path)) as opened:
        opened.initialize()
        assert await opened.has_outdated_vectors() is False


# --- Giving other programs a turn ---


async def write_slowly(storage: StorageAdapter, uri: str) -> None:
    """Save a record in a block that takes long enough to owe others a pause."""
    with storage.transaction():
        await save_record(storage, uri)
        work_hard()


def work_hard() -> None:
    """Hold everything up, as a plugin does that is busy."""
    time.sleep(0.25)


async def test_another_program_can_write_during_a_large_batch(
    storage: StorageAdapter,
) -> None:
    await save_record(storage, "note://old")
    with ThreadPoolExecutor() as elsewhere:
        # Given another program that wants to write while a batch goes on
        with storage.transaction():
            change = "UPDATE documents SET plugin = 'other' WHERE uri = 'note://old'"
            writing = elsewhere.submit(run_sql, storage, change)
            await write_slowly(storage, "note://new")
            assert not writing.done()

        # When the batch goes on without an end
        for number in range(4):
            await storage.let_others_write()
            await write_slowly(storage, f"note://{number}")

        # Then the other program got its turn before the batch was done
        assert writing.done()
    assert read_records(storage)[0].plugin == "other"


async def test_a_batch_that_writes_little_is_not_slowed_down(
    storage: StorageAdapter,
) -> None:
    # Given a batch of small sources, just after a pause
    await write_slowly(storage, "note://1")
    await storage.let_others_write()
    started = time.monotonic()

    # When each gives others a turn
    for _ in range(100):
        await storage.let_others_write()

    # Then that takes no time to speak of
    assert time.monotonic() - started < 0.1


# --- Errors after which SQLite itself undoes everything ---


@pytest.fixture
def full_disk(storage: StorageAdapter) -> None:
    """Make SQLite undo the whole transaction that saves ``note://too-large``."""
    run_sql(
        storage,
        "CREATE TRIGGER full_disk AFTER INSERT ON documents "
        "WHEN NEW.uri = 'note://too-large' "
        "BEGIN SELECT RAISE(ROLLBACK, 'disk is full'); END",
    )


@pytest.mark.usefixtures("full_disk")
@pytest.mark.parametrize("goes_on", [True, False], ids=["writes more", "just ends"])
async def test_a_block_that_sqlite_undid_cannot_go_on(
    storage: StorageAdapter, *, goes_on: bool
) -> None:
    # Given a block that overlooks an error after which SQLite undid all of it,
    # and then writes more, or ends as if all was well
    async def overlook_an_error() -> None:
        with storage.transaction():
            await save_record(storage, "note://1")
            with pytest.raises(sqlite3.Error, match="disk is full"):
                await save_record(storage, "note://too-large")
            if goes_on:
                await save_record(storage, "note://2")

    # When it runs, then it fails, and nothing of it is stored
    with pytest.raises(sqlite3.OperationalError, match="undid this whole step"):
        await overlook_an_error()
    assert count_parts(storage) == NOTHING


@pytest.mark.usefixtures("full_disk")
async def test_an_error_survives_when_sqlite_undoes_everything(
    storage: StorageAdapter,
) -> None:
    # Given a block that fails with an error after which SQLite undid all of it
    with pytest.raises(sqlite3.Error, match="disk is full"), storage.transaction():
        await save_record(storage, "note://too-large")

    # When another record is saved, then it is stored as usual
    await save_record(storage, "note://later")
    assert [record.uri for record in read_records(storage)] == ["note://later"]
