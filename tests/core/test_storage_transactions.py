"""Tests for writes that succeed or fail as one step."""

import sqlite3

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
