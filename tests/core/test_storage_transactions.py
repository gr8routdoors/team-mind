"""Tests for writes that succeed or fail as one step."""

import asyncio
import sqlite3
import time

import pytest

from team_mind_mcp.storage import StorageAdapter


@pytest.fixture
def storage(tmp_path):
    adapter = StorageAdapter(str(tmp_path / "test.sqlite"))
    adapter.initialize()
    yield adapter
    adapter.close()


def _save(storage, uri):
    storage.save_payload(uri, {}, [0.0] * 768, plugin="p", record_type="note")


def _stored(tmp_path):
    """What another program sees in the database."""
    with sqlite3.connect(tmp_path / "test.sqlite") as other:
        return [
            row[0] for row in other.execute("SELECT uri FROM documents ORDER BY id")
        ]


def test_writes_in_a_block_are_stored_together(storage, tmp_path):
    # Given a block with two writes
    with storage.transaction():
        _save(storage, "note://1")
        _save(storage, "note://2")

        # Then nobody else sees half of it
        assert _stored(tmp_path) == []

    # And once the block is over, everything is there
    assert _stored(tmp_path) == ["note://1", "note://2"]


def test_a_block_that_fails_leaves_nothing(storage, tmp_path):
    # Given a block that replaces a record and then fails
    _save(storage, "note://old")
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.delete_by_uri("note://old", "p", "note")
            _save(storage, "note://new")
            raise RuntimeError("stopped")

    # Then the old record is still there, also for later writes
    _save(storage, "note://later")
    assert _stored(tmp_path) == ["note://old", "note://later"]


def test_an_inner_block_that_fails_undoes_only_itself(storage, tmp_path):
    # Given a block that carries on after an inner one failed
    with storage.transaction():
        _save(storage, "note://1")
        with pytest.raises(RuntimeError):
            with storage.transaction():
                _save(storage, "note://2")
                raise RuntimeError("stopped")
        _save(storage, "note://3")

    # Then only the inner block's write is missing
    assert _stored(tmp_path) == ["note://1", "note://3"]


def test_other_writers_wait_from_the_start_of_a_block(storage, tmp_path):
    # Given a block that has written nothing yet
    with storage.transaction():
        # When another program wants to write
        # Then it is not its turn
        with sqlite3.connect(tmp_path / "test.sqlite", timeout=0) as other:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("DELETE FROM documents")


@pytest.mark.asyncio
async def test_another_program_can_write_during_a_large_batch(storage, tmp_path):
    # Given another program that wants to write
    def write():
        with sqlite3.connect(tmp_path / "test.sqlite", timeout=10) as other:
            other.execute("DELETE FROM documents WHERE uri = 'note://none'")

    writing = None

    # When a batch goes on without an end
    for number in range(5):
        with storage.transaction():
            _save(storage, f"note://{number}")
            if writing is None:
                writing = asyncio.create_task(asyncio.to_thread(write))
            time.sleep(0.25)
        await storage.let_others_write()

    # Then the other program got its turn before the batch was done
    assert writing.done()
    await writing


@pytest.mark.asyncio
async def test_a_batch_that_writes_little_is_not_slowed_down(storage):
    # Given a batch of small sources, just after a pause
    with storage.transaction():
        time.sleep(0.25)
    await storage.let_others_write()
    started = time.monotonic()

    # When each gives others a turn
    for _ in range(100):
        await storage.let_others_write()

    # Then that takes no time to speak of
    assert time.monotonic() - started < 0.1


def test_a_program_waits_for_another_to_finish_writing(storage):
    # Given a connection
    # When asked how long it waits for the write lock
    [[milliseconds]] = storage._conn.execute("PRAGMA busy_timeout")

    # Then it is long enough for another program to store a large document
    assert milliseconds == 10_000


def test_a_source_with_no_sent_text_needs_no_turn_to_write(storage, tmp_path):
    # Given a stored source, and another program that is writing
    _save(storage, "note://1")
    storage._conn.execute("PRAGMA busy_timeout = 0")
    other = sqlite3.connect(tmp_path / "test.sqlite")
    other.execute("BEGIN IMMEDIATE")

    # When the pipeline drops the text that might have been sent in for it
    # Then there is nothing to drop, so nothing to wait for
    storage.keep_sent_text("note://1", "plugin", None)
    other.close()


def test_a_block_that_sqlite_undid_cannot_go_on(storage, tmp_path):
    # Given a block in which SQLite itself undoes everything, unnoticed
    for goes_on in (True, False):
        with pytest.raises(sqlite3.OperationalError, match="undid this whole step"):
            with storage.transaction():
                _save(storage, "note://1")
                storage._conn.execute("ROLLBACK")

                # When it writes more, or ends as if all was well
                if goes_on:
                    _save(storage, "note://2")

        # Then it fails, and nothing of it is stored
        assert _stored(tmp_path) == []


def test_an_error_survives_when_sqlite_undoes_everything(storage, tmp_path):
    # Given an inner block in which SQLite itself ends the transaction
    # When it raises
    # Then the caller sees the real error, and storage still works
    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        with storage.transaction():
            with storage.transaction():
                storage._conn.execute("ROLLBACK")
                raise sqlite3.OperationalError("disk is full")
    _save(storage, "note://later")
    assert _stored(tmp_path) == ["note://later"]


def test_a_database_opens_while_another_program_writes(tmp_path):
    # Given a database without records, and a program that is writing to it
    path = tmp_path / "database.sqlite"
    StorageAdapter(path).initialize()
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")

    # When it is opened again
    started = time.monotonic()
    storage = StorageAdapter(path)
    storage.initialize()

    # Then it doesn't have to wait for that program
    assert time.monotonic() - started < 5
    writer.close()
    storage.close()
