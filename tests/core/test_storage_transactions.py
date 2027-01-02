"""Tests for writes that succeed or fail as one step."""

import pytest
from stored import read_records, save_record

from team_mind_mcp.storage import RecordKey, StorageAdapter


def committed(storage: StorageAdapter) -> list[str]:
    """The URIs of the records that another program sees."""
    return [record.uri for record in read_records(storage)]


async def test_writes_in_a_block_are_stored_together(storage: StorageAdapter) -> None:
    # Given a block with two writes
    with storage.transaction():
        await save_record(storage, "note://1")
        await save_record(storage, "note://2")

        # Then nobody else sees half of it
        assert committed(storage) == []

    # And once the block is over, everything is there
    assert committed(storage) == ["note://1", "note://2"]


async def test_a_block_that_fails_leaves_nothing(storage: StorageAdapter) -> None:
    # Given a record, and a block that replaces it and then fails
    await save_record(storage, "note://old")

    async def replace_and_fail() -> None:
        with storage.transaction():
            await storage.delete(RecordKey("note://old", "notes", "note"))
            await save_record(storage, "note://new")
            raise RuntimeError("stopped")

    # When the block runs, and another record is saved afterwards
    with pytest.raises(RuntimeError, match="stopped"):
        await replace_and_fail()
    await save_record(storage, "note://later")

    # Then the old record is still there, and the new one isn't
    assert committed(storage) == ["note://old", "note://later"]


async def test_an_inner_block_that_fails_undoes_only_itself(
    storage: StorageAdapter,
) -> None:
    # Given a block that fails after a write
    async def save_and_fail() -> None:
        with storage.transaction():
            await save_record(storage, "note://2")
            raise RuntimeError("stopped")

    # When it is part of another one, which carries on
    with storage.transaction():
        await save_record(storage, "note://1")
        with pytest.raises(RuntimeError, match="stopped"):
            await save_and_fail()
        await save_record(storage, "note://3")

    # Then only the inner block's write is missing
    assert committed(storage) == ["note://1", "note://3"]
