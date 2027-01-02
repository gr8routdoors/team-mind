"""How a store keeps its vectors up to date, and when a search finds what is new."""

from collections import Counter

import pytest
from stored import ANY_VECTOR, find_nearest, save_parent, save_record, vector

from team_mind_mcp.storage import RecordStore, RecordType, StoredRecord

NOTE = RecordType("notes", "note")


async def read_all(records: RecordStore, record_type: RecordType) -> list[StoredRecord]:
    return [record async for record in records.each_record(record_type)]


async def test_a_new_store_has_current_vectors(records: RecordStore) -> None:
    # Given a new store, and one in which something was saved
    assert not await records.has_outdated_vectors()
    await save_record(records)
    assert not await records.has_outdated_vectors()

    # When its vectors are marked as current, then they still are
    await records.mark_vectors_current()
    assert not await records.has_outdated_vectors()


async def test_the_records_with_a_vector_are_counted_by_type(
    records: RecordStore,
) -> None:
    # Given records of three types, one without a vector, and a document
    await save_record(records, "note://1")
    await save_record(records, "note://2")
    await save_record(records, "note://3", near=None)
    await save_record(records, "note://1", plugin="other")
    await save_record(records, "note://1", record_type="task", near=None)
    await save_parent(records, "file:///page.md")

    # When they are counted, then only those that have a vector are
    assert await records.count_vectors() == Counter(
        {NOTE: 2, RecordType("other", "note"): 1}
    )


async def test_each_record_of_a_type_comes_in_its_turn(records: RecordStore) -> None:
    # Given more records of a type than a store might read at a time, and others
    await save_parent(records, "file:///page.md", record_type="note")
    saved = [
        await save_record(records, f"note://{number}", {"number": number})
        for number in range(250)
    ]
    await save_record(records, "note://1", plugin="other")
    await save_record(records, "note://1", record_type="task")

    # When all of that type are read, then they come in the order they were saved
    assert await read_all(records, NOTE) == [
        StoredRecord(id=record, metadata={"number": number})
        for number, record in enumerate(saved)
    ]


async def test_records_can_be_changed_while_they_are_read(records: RecordStore) -> None:
    # Given two records
    for uri in ("note://1", "note://2"):
        await save_record(records, uri, near=vector(1.0))

    # When each gets a new vector on the way
    async for record in records.each_record(NOTE):
        await records.replace_vector(record, vector(0.0, 1.0))

    # Then a search finds both there
    found = await find_nearest(records, vector(0.0, 1.0))
    assert [record.distance for record in found] == pytest.approx([0, 0], abs=1e-6)


async def test_a_record_that_has_changed_since_keeps_its_newer_vector(
    records: RecordStore,
) -> None:
    # Given a record that was read before it got a new text and vector
    await save_record(records, metadata={"text": "Old"}, near=vector(1.0))
    [old] = await read_all(records, NOTE)
    await save_record(records, metadata={"text": "New"}, near=vector(0.0, 1.0))

    # When the vector for the old text arrives
    await records.replace_vector(old, vector(1.0))

    # Then the one for the new text stays
    [found] = await find_nearest(records, vector(0.0, 1.0))
    assert found.distance == pytest.approx(0, abs=1e-6)


async def test_after_waiting_a_search_finds_what_was_saved(
    records: RecordStore,
) -> None:
    record = await save_record(records)

    await records.wait_until_findable()

    [found] = await records.find_nearest(ANY_VECTOR, limit=5)
    assert found.id == record
