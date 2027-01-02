"""
SPEC-011 / STORY-007: Delete Operations

The record is named by its key (SPEC-013). Deleting one by its id is gone.
"""

from typing import NamedTuple

import pytest
from stored import find_all, find_uris, save_parent, save_record

from team_mind_mcp.storage import RecordKey, RecordStore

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
    records: RecordStore, document: Document
) -> None:
    """
    AC-001: deleting a document deletes it and all its segments.
    AC-007: it returns how many were deleted: the document and each segment.
    """
    # Given a document with three segments
    # When it is deleted
    count = await records.delete(RecordKey(PAGE, "notes", "document"))

    # Then all four are counted, and nothing is left to read or to find
    assert count == 1 + len(document.segments)
    for uri in (PAGE, f"{PAGE}#0", f"{PAGE}#1", f"{PAGE}#2"):
        assert await records.documents_at(uri) == []
    assert await find_all(records) == []
    assert await find_uris(records) == []


async def test_deleting_a_segment_deletes_only_that_segment(
    records: RecordStore, document: Document
) -> None:
    """
    AC-002: deleting a segment leaves its document and the other segments alone.
    """
    # Given a document with three segments
    # When one segment is deleted
    count = await records.delete(RecordKey(f"{PAGE}#0", "notes", "note"))

    # Then only that one is gone
    assert count == 1
    [left] = await records.documents_at(PAGE)
    assert left.id == document.parent
    assert [segment.id for segment in left.segments] == document.segments[1:]
    assert sorted(await find_uris(records)) == [f"{PAGE}#1", f"{PAGE}#2"]


async def test_deleting_a_standalone_record_deletes_just_that(
    records: RecordStore,
) -> None:
    """
    AC-003: deleting a record without segments deletes just that record.
    """
    # Given a record with neither a parent nor segments, and another one
    await save_record(records, "note://1")
    await save_record(records, "note://2")

    # When it is deleted
    count = await records.delete(RecordKey("note://1", "notes", "note"))

    # Then it is gone, and the other one stays
    assert count == 1
    assert await records.documents_at("note://1") == []
    assert await find_uris(records) == ["note://2"]


@pytest.mark.parametrize(
    ("plugin", "record_type"), [("other", "note"), ("notes", "recipe")]
)
async def test_deleting_a_record_spares_other_plugins_and_record_types(
    records: RecordStore, plugin: str, record_type: str
) -> None:
    # Given two records under one URI, of another plugin or another type
    await save_record(records, plugin="notes", record_type="note")
    spared = await save_record(records, plugin=plugin, record_type=record_type)

    # When only the first is meant
    count = await records.delete(RecordKey("note://1", "notes", "note"))

    # Then the other stays
    assert count == 1
    assert [document.id for document in await records.documents_at("note://1")] == [
        spared
    ]


async def test_deleting_what_is_not_there_deletes_nothing(
    records: RecordStore,
) -> None:
    """
    AC-008: a delete returns 0 and does nothing when there is no such record.
    """
    # Given a store with one record
    await save_record(records)

    # When a record that isn't there is deleted
    count = await records.delete(RecordKey("note://missing", "notes", "note"))

    # Then nothing is
    assert count == 0
    assert await find_uris(records) == ["note://1"]
