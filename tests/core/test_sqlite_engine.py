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
from stored import find_uris, keep_text, read_records, run_sql, save_record

from team_mind_mcp.storage import RecordKey, StorageAdapter
from team_mind_mcp.storage.sqlite.data_file import DataFile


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
def file(storage: StorageAdapter) -> Iterator[DataFile]:
    """The file of the storage, opened once more to write to it in steps."""
    with closing(DataFile(storage.db_path)) as file:
        file.open()
        yield file


def add(file: DataFile, uri: str, text: str = "") -> None:
    """Add a record with no more than it needs."""
    add_document = "INSERT INTO documents (uri, metadata) VALUES (?, json_array(?))"
    file.connection.execute(add_document, (uri, text))


def uris_seen_by(program: sqlite3.Connection) -> list[str]:
    """The URIs of the records that another program finds."""
    return [uri for (uri,) in program.execute("SELECT uri FROM documents ORDER BY id")]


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


def test_other_writers_wait_from_the_start_of_a_step(
    file: DataFile, other_program: sqlite3.Connection
) -> None:
    # Given a step that has written nothing yet
    # When another program wants to write, then it is not its turn
    with file.transaction(), pytest.raises(sqlite3.OperationalError, match="locked"):
        other_program.execute("BEGIN IMMEDIATE")

    # And after the step it is
    other_program.execute("BEGIN IMMEDIATE")


def test_others_can_read_during_a_large_step(
    file: DataFile, other_program: sqlite3.Connection
) -> None:
    # Given a step that writes more than SQLite keeps in memory by itself
    with file.transaction():
        add(file, "note://1", "x" * 5_000_000)

        # When another program reads, then it sees what was there before
        assert uris_seen_by(other_program) == []

    # And after the step it sees what is new
    assert uris_seen_by(other_program) == ["note://1"]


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


# --- Writing in steps ---


def test_a_step_that_fails_leaves_nothing(
    file: DataFile, other_program: sqlite3.Connection
) -> None:
    # Given a step that changes something and then fails
    with file.transaction():
        add(file, "note://old")

    def replace_and_fail() -> None:
        with file.transaction():
            file.connection.execute("DELETE FROM documents")
            add(file, "note://new")
            raise RuntimeError("stopped")

    # When it runs, and another one after it
    with pytest.raises(RuntimeError, match="stopped"):
        replace_and_fail()
    with file.transaction():
        add(file, "note://later")

    # Then only what the other one wrote is new
    assert uris_seen_by(other_program) == ["note://old", "note://later"]


async def test_a_deletion_that_fails_halfway_deletes_nothing(
    storage: StorageAdapter,
) -> None:
    # Given a record that can't be deleted, which is found out after its vector
    await save_record(storage)
    run_sql(
        storage,
        "CREATE TRIGGER full_disk BEFORE DELETE ON documents "
        "BEGIN SELECT RAISE(FAIL, 'disk is full'); END",
    )

    # When it is to be deleted, then that fails
    with pytest.raises(sqlite3.Error, match="disk is full"):
        await storage.delete(RecordKey("note://1", "notes", "note"))

    # And it is still there, with its vector
    assert await find_uris(storage) == ["note://1"]


async def test_the_storage_goes_on_after_sqlite_undid_a_step_by_itself(
    storage: StorageAdapter,
) -> None:
    # Given a disk that is full once a certain record is saved
    run_sql(
        storage,
        "CREATE TRIGGER full_disk AFTER INSERT ON documents "
        "WHEN NEW.uri = 'note://too-large' "
        "BEGIN SELECT RAISE(ROLLBACK, 'disk is full'); END",
    )

    # When that record is saved, then the error tells of it
    with pytest.raises(sqlite3.Error, match="disk is full"):
        await save_record(storage, "note://too-large")

    # And another record is stored as usual
    await save_record(storage, "note://later")
    assert [record.uri for record in read_records(storage)] == ["note://later"]


# --- Giving other programs a turn ---


def write_slowly(file: DataFile, uri: str) -> None:
    """Add a record in a step that takes long enough to owe others a pause."""
    with file.transaction():
        add(file, uri)
        work_hard()


def work_hard() -> None:
    """Hold everything up, as a plugin does that is busy."""
    time.sleep(0.25)


async def test_another_program_can_write_during_a_large_batch(
    storage: StorageAdapter, file: DataFile
) -> None:
    await save_record(storage, "note://old")
    with ThreadPoolExecutor() as elsewhere:
        # Given another program that wants to write while a batch goes on
        with file.transaction():
            change = "UPDATE documents SET plugin = 'other' WHERE uri = 'note://old'"
            writing = elsewhere.submit(run_sql, storage, change)
            add(file, "note://new")
            work_hard()
            assert not writing.done()

        # When the batch goes on without an end
        for number in range(4):
            await file.let_others_write()
            write_slowly(file, f"note://{number}")

        # Then the other program got its turn before the batch was done
        assert writing.done()
    assert read_records(storage)[0].plugin == "other"


async def test_a_batch_that_writes_little_is_not_slowed_down(file: DataFile) -> None:
    # Given a batch of small sources, just after a pause
    write_slowly(file, "note://1")
    await file.let_others_write()
    started = time.monotonic()

    # When each gives others a turn
    for _ in range(100):
        await file.let_others_write()

    # Then that takes no time to speak of
    assert time.monotonic() - started < 0.1
