"""
SPEC-011 / STORY-007: Delete Operations

The record is named by its key (SPEC-013). Deleting one by its id is gone.
"""

from typing import NamedTuple

import pytest
from stored import (
    NOTHING,
    WHOLE_RECORD,
    Parts,
    count_parts,
    read_records,
    save_copy,
    save_parent,
    save_record,
)

from team_mind_mcp.storage import RecordKey, RecordStore
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore

PAGE = "file:///docs/guide.md"


class Document(NamedTuple):
    """The ids of a stored document and its segments."""

    parent: int
    segments: list[int]


@pytest.fixture
async def document(records: RecordStore) -> Document:
    """A document at ``PAGE`` with three segments, each with a URI of its own."""
    parent = await save_parent(records, PAGE)
    segments = [
        await save_record(records, f"{PAGE}#{number}", parent_id=parent)
        for number in range(3)
    ]
    return Document(parent, segments)


async def test_deleting_a_document_deletes_its_segments(
    records: SqliteRecordStore, document: Document
) -> None:
    """
    AC-001: deleting a document deletes it and all its segments.
    AC-007: it returns how many were deleted: the document and each segment.
    """
    # Given a document with three segments
    # When it is deleted
    count = await records.delete(RecordKey(PAGE, "notes", "document"))

    # Then all four are counted, and no row, weight or vector is left
    assert count == 1 + len(document.segments)
    assert count_parts(records) == NOTHING


async def test_deleting_a_segment_deletes_only_that_segment(
    records: SqliteRecordStore, document: Document
) -> None:
    """
    AC-002: deleting a segment leaves its document and the other segments alone.
    """
    # Given a document with three segments
    first, *others = document.segments

    # When one segment is deleted
    count = await records.delete(RecordKey(f"{PAGE}#0", "notes", "note"))

    # Then only that one is gone
    assert count == 1
    assert count_parts(records, first) == NOTHING
    assert count_parts(records, document.parent) == Parts(documents=1)
    assert [count_parts(records, other) for other in others] == [WHOLE_RECORD] * 2


async def test_deleting_a_standalone_record_deletes_just_that(
    records: SqliteRecordStore,
) -> None:
    """
    AC-003: deleting a record without segments deletes just that record.
    """
    # Given a record with neither a parent nor segments, and another one
    record = await save_record(records, "note://1")
    other = await save_record(records, "note://2")

    # When it is deleted
    count = await records.delete(RecordKey("note://1", "notes", "note"))

    # Then it is gone, and the other one stays
    assert count == 1
    assert count_parts(records, record) == NOTHING
    assert count_parts(records, other) == WHOLE_RECORD


async def test_deleting_what_was_stored_twice_deletes_both(
    records: SqliteRecordStore,
) -> None:
    # Given an older file with two records under one key, and one under another
    record = await save_record(records, "note://1")
    copy = save_copy(records, record)
    other = await save_record(records, "note://2")

    # When the first key is deleted
    count = await records.delete(RecordKey("note://1", "notes", "note"))

    # Then nothing of either is left, and the other record stays
    assert count == 2
    assert [count_parts(records, each) for each in (record, copy)] == [NOTHING] * 2
    assert [stored.id for stored in read_records(records)] == [other]


@pytest.mark.parametrize(
    ("plugin", "record_type"), [("other", "note"), ("notes", "recipe")]
)
async def test_deleting_a_record_spares_other_plugins_and_record_types(
    records: SqliteRecordStore, plugin: str, record_type: str
) -> None:
    # Given two records under one URI, of another plugin or another type
    await save_record(records, plugin="notes", record_type="note")
    spared = await save_record(records, plugin=plugin, record_type=record_type)

    # When only the first is meant
    count = await records.delete(RecordKey("note://1", "notes", "note"))

    # Then the other stays
    assert count == 1
    assert [record.id for record in read_records(records)] == [spared]


async def test_deleting_what_is_not_there_deletes_nothing(
    records: SqliteRecordStore,
) -> None:
    """
    AC-008: a delete returns 0 and does nothing when there is no such record.
    """
    # Given a store with one record
    record = await save_record(records)

    # When a record that isn't there is deleted
    count = await records.delete(RecordKey("note://missing", "notes", "note"))

    # Then nothing is
    assert count == 0
    assert count_parts(records, record) == WHOLE_RECORD
