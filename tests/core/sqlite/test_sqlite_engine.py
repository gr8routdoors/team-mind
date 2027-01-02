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
from pathlib import Path
from typing import Any

import pytest
from looking_inside import open_file, read_record, read_records, read_vector, run_sql
from stored import find_uris, keep_text, rate, save_parent, save_record, vector

from team_mind_mcp.storage import (
    DocumentDraft,
    RecordDraft,
    RecordKey,
    RecordStore,
    SegmentDraft,
    SourceDraft,
    StorageError,
)
from team_mind_mcp.storage.errors import RecordTooLargeError, describe_error
from team_mind_mcp.storage.sqlite import writes
from team_mind_mcp.storage.sqlite.data_file import DataFile
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore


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
def file(records: SqliteRecordStore) -> Iterator[DataFile]:
    """The file with the records, opened once more to write to it in steps."""
    with closing(DataFile(records.path)) as file:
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
def other_program(records: SqliteRecordStore) -> Iterator[sqlite3.Connection]:
    """Another program's connection to the same database. It never waits."""
    with closing(sqlite3.connect(records.path, timeout=0)) as connection:
        connection.isolation_level = None
        yield connection


# --- The vector extension ---


def test_without_the_vector_extension_nothing_is_opened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    connections: list[sqlite3.Connection],
) -> None:
    """AC-002: Vector Extension Required"""

    # Given an installation in which sqlite-vec can't be loaded
    def fail(_: sqlite3.Connection) -> None:
        raise ImportError("no such module")

    monkeypatch.setattr("sqlite_vec.load", fail)
    file = DataFile(str(tmp_path / "team-mind.db"))

    # When a file is opened, then the error names what is missing
    with pytest.raises(RuntimeError, match="failed to load sqlite-vec: no such module"):
        file.open()

    # And it has no connection left
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = file.connection
    [connection] = connections
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


# --- Waiting for other programs ---


def test_an_open_file_waits_ten_seconds_for_its_turn_to_write(
    tmp_path: Path,
    connections: list[sqlite3.Connection],
) -> None:
    # Given an open file
    with closing(DataFile(str(tmp_path / "team-mind.db"))) as file:
        file.open()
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
    records: RecordStore, other_program: sqlite3.Connection
) -> None:
    # Given a stored source, and another program that is writing
    await save_record(records, "note://1")
    other_program.execute("BEGIN IMMEDIATE")
    with pytest.raises(StorageError, match="locked"):
        await save_record(records, "note://2")

    # When the pipeline drops the text that might have been sent in for the source
    # Then there is nothing to drop, so nothing to wait for
    await keep_text(records, "note://1", "notes", None)


@pytest.mark.usefixtures("no_waiting")
async def test_a_database_opens_while_another_program_writes(
    records: SqliteRecordStore, other_program: sqlite3.Connection
) -> None:
    # Given a database without records, and a program that is writing to it
    other_program.execute("BEGIN IMMEDIATE")

    # When it is opened once more, then it doesn't have to wait for that program
    with open_file(records.path) as opened:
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
    records: SqliteRecordStore,
) -> None:
    # Given a record that can't be deleted, which is found out after its vector
    await save_record(records)
    run_sql(
        records,
        "CREATE TRIGGER full_disk BEFORE DELETE ON documents "
        "BEGIN SELECT RAISE(FAIL, 'disk is full'); END",
    )

    # When it is to be deleted, then that fails
    with pytest.raises(StorageError, match="disk is full"):
        await records.delete(RecordKey("note://1", "notes", "note"))

    # And it is still there, with its vector
    assert await find_uris(records) == ["note://1"]


async def test_saving_goes_on_after_sqlite_undid_a_step_by_itself(
    records: SqliteRecordStore,
) -> None:
    # Given a disk that is full once a certain record is saved
    run_sql(
        records,
        "CREATE TRIGGER full_disk AFTER INSERT ON documents "
        "WHEN NEW.uri = 'note://too-large' "
        "BEGIN SELECT RAISE(ROLLBACK, 'disk is full'); END",
    )

    # When that record is saved, then the error tells of it
    with pytest.raises(StorageError, match="disk is full"):
        await save_record(records, "note://too-large")

    # And another record is stored as usual
    await save_record(records, "note://later")
    assert [record.uri for record in read_records(records)] == ["note://later"]


@pytest.mark.parametrize(
    ("stopped", "raised"),
    [
        (sqlite3.OperationalError("disk is full"), StorageError),
        (KeyboardInterrupt(), KeyboardInterrupt),
    ],
    ids=["full disk", "interruption"],
)
async def test_a_source_that_is_stored_halfway_keeps_its_old_version(
    records: SqliteRecordStore,
    monkeypatch: pytest.MonkeyPatch,
    stopped: BaseException,
    raised: type[BaseException],
) -> None:
    # Given a stored source with a segment
    page = RecordKey("file:///page.md", "notes", "document")
    parent = await save_parent(records, page.uri, {"version": 1})
    await save_record(records, "file:///page.md#1", parent_id=parent)
    before = read_records(records)

    # When storing a new version stops, with the old one gone and its document written
    def stop(*_: object) -> None:
        raise stopped

    found = await records.find_source(page)
    segment = RecordDraft(
        key=RecordKey("file:///page.md#1", "notes", "note"),
        metadata={},
        content_hash="",
    )
    document = DocumentDraft(key=page, metadata={"version": 2}, content_hash="")
    source = SourceDraft(document, [SegmentDraft(segment)])
    with monkeypatch.context() as stopping:
        stopping.setattr(writes, "add_weight", stop)
        with pytest.raises(raised):
            await records.replace_source(source, replacing=found.revision)

    # Then the old one is whole
    assert read_records(records) == before
    assert await find_uris(records) == ["file:///page.md#1"]

    # And when it is stored again, then it takes the place of the old one
    saved = await records.replace_source(source, replacing=found.revision)
    [stored] = await records.documents_at(page.uri)
    assert (stored.id, stored.metadata) == (saved.document_id, {"version": 2})


async def test_an_update_that_stops_halfway_changes_nothing(
    records: SqliteRecordStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a record, and a disk that is full at the last step of an update
    record = await save_record(records, metadata={"version": 1}, near=vector(1.0))

    def fail(*_: object) -> None:
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(writes, "change_half_life", fail)

    # When the record is saved again
    with pytest.raises(StorageError, match="disk is full"):
        await save_record(records, metadata={"version": 2}, near=vector(0.0, 1.0))

    # Then it is as it was, and so is its vector
    assert read_record(records, record).metadata == {"version": 1}
    assert read_vector(records, record) == vector(1.0)


# --- What SQLite says went wrong ---


async def test_an_error_goes_by_the_name_that_sqlite_has_for_it(
    records: SqliteRecordStore,
) -> None:
    # Given a file whose records are gone
    run_sql(records, "DROP TABLE documents")

    # When they are read
    with pytest.raises(StorageError) as raised:
        await records.documents_at("note://1")

    # Then the error is that of any store, but tells what SQLite's own one was
    assert isinstance(raised.value.__cause__, sqlite3.OperationalError)
    assert describe_error(raised.value) == (
        "OperationalError: no such table: documents"
    )


async def test_a_record_that_is_too_large_is_refused(file: DataFile) -> None:
    # Given a file that takes less than usual in one place
    file.connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 10_000)
    records = SqliteRecordStore(file.path, lambda: file)

    # When more is saved, then it is refused
    with pytest.raises(RecordTooLargeError, match="too big"):
        await save_record(records, metadata={"text": "x" * 20_000})


async def test_an_id_that_is_too_large_for_sqlite_is_an_error_of_the_store(
    records: SqliteRecordStore,
) -> None:
    with pytest.raises(StorageError, match="int too large"):
        await rate(records, 2**70, 1)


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
    records: SqliteRecordStore, file: DataFile
) -> None:
    await save_record(records, "note://old")
    with ThreadPoolExecutor() as elsewhere:
        # Given another program that wants to write while a batch goes on
        with file.transaction():
            change = "UPDATE documents SET plugin = 'other' WHERE uri = 'note://old'"
            writing = elsewhere.submit(run_sql, records, change)
            add(file, "note://new")
            work_hard()
            assert not writing.done()

        # When the batch goes on without an end
        for number in range(4):
            await file.let_others_write()
            write_slowly(file, f"note://{number}")

        # Then the other program got its turn before the batch was done
        assert writing.done()
    assert read_records(records)[0].plugin == "other"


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
