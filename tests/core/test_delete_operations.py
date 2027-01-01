"""
SPEC-011 / STORY-007: Delete Operations (Cascade + delete_by_id)
"""

from typing import NamedTuple

import pytest
from stored import (
    NOTHING,
    WHOLE_RECORD,
    Parts,
    count_parts,
    save_parent,
    save_record,
)

from team_mind_mcp.storage import StorageAdapter

PAGE = "file:///docs/guide.md"


class Document(NamedTuple):
    """The ids of a stored document and its segments."""

    parent: int
    segments: list[int]


@pytest.fixture
def document(storage: StorageAdapter) -> Document:
    """A document at ``PAGE`` with three segments, each with a URI of its own."""
    parent = save_parent(storage, PAGE)
    segments = [
        save_record(storage, f"{PAGE}#{number}", parent_id=parent)
        for number in range(3)
    ]
    return Document(parent, segments)


# --- delete_by_uri ---


def test_deleting_a_document_by_uri_deletes_its_segments(
    storage: StorageAdapter, document: Document
) -> None:
    """
    AC-001: delete_by_uri on a parent deletes it and all its segments.
    """
    # Given a document with three segments
    # When it is deleted by its URI
    count = storage.delete_by_uri(PAGE, "notes", "document")

    # Then all four are counted, and no row, weight or vector is left
    assert count == 1 + len(document.segments)
    assert count_parts(storage) == NOTHING


def test_deleting_a_segment_by_uri_deletes_only_that_segment(
    storage: StorageAdapter, document: Document
) -> None:
    """
    AC-002: delete_by_uri on a segment's own URI deletes only that segment.
    """
    # Given a document with three segments
    first, *others = document.segments

    # When one segment is deleted by its URI
    count = storage.delete_by_uri(f"{PAGE}#0", "notes", "note")

    # Then only that one is gone
    assert count == 1
    assert count_parts(storage, first) == NOTHING
    assert count_parts(storage, document.parent) == Parts(documents=1)
    assert [count_parts(storage, other) for other in others] == [WHOLE_RECORD] * 2


def test_deleting_a_standalone_record_by_uri_deletes_just_that(
    storage: StorageAdapter,
) -> None:
    """
    AC-003: delete_by_uri on a record without segments deletes just that record.
    """
    # Given a record with neither a parent nor segments, and another one
    record = save_record(storage, "note://1")
    other = save_record(storage, "note://2")

    # When it is deleted by its URI
    count = storage.delete_by_uri("note://1", "notes", "note")

    # Then it is gone, and the other one stays
    assert count == 1
    assert count_parts(storage, record) == NOTHING
    assert count_parts(storage, other) == WHOLE_RECORD


# --- delete_by_id ---


def test_deleting_a_document_by_id_deletes_its_segments(
    storage: StorageAdapter, document: Document
) -> None:
    """
    AC-004: delete_by_id on a parent deletes all its segments, then the parent.
    AC-007: it returns how many were deleted: the parent and each segment.
    """
    # Given a document with three segments
    # When it is deleted by its id
    count = storage.delete_by_id(document.parent)

    # Then all four are counted, and no row, weight or vector is left
    assert count == 1 + len(document.segments)
    assert count_parts(storage) == NOTHING


def test_deleting_a_segment_by_id_deletes_only_that_segment(
    storage: StorageAdapter, document: Document
) -> None:
    """
    AC-005: delete_by_id on a segment leaves its parent and siblings alone.
    """
    # Given a document with three segments
    first, *others = document.segments

    # When one segment is deleted by its id
    count = storage.delete_by_id(first)

    # Then only that one is gone
    assert count == 1
    assert count_parts(storage, first) == NOTHING
    assert count_parts(storage, document.parent) == Parts(documents=1)
    assert [count_parts(storage, other) for other in others] == [WHOLE_RECORD] * 2


def test_deleting_a_standalone_record_by_id_deletes_just_that(
    storage: StorageAdapter,
) -> None:
    """
    AC-006: delete_by_id on a record without segments deletes just that record.
    AC-007: it returns how many were deleted: one.
    """
    # Given a record with neither a parent nor segments, and another one
    record = save_record(storage, "note://1")
    other = save_record(storage, "note://2")

    # When it is deleted by its id
    count = storage.delete_by_id(record)

    # Then it is gone, and the other one stays
    assert count == 1
    assert count_parts(storage, record) == NOTHING
    assert count_parts(storage, other) == WHOLE_RECORD


def test_deleting_an_unknown_id_does_nothing(storage: StorageAdapter) -> None:
    """
    AC-008: delete_by_id returns 0 and does nothing when the id does not exist.
    """
    # Given a store with one record
    record = save_record(storage)

    # When an id that isn't there is deleted
    count = storage.delete_by_id(99999)

    # Then nothing is
    assert count == 0
    assert count_parts(storage, record) == WHOLE_RECORD
