"""
SPEC-011 / STORY-005: Get Document with Segments
SPEC-011 / STORY-006: Aggregate Parent Scoring
SPEC-011 / STORY-010: Segment Ordering
"""

from typing import NamedTuple

import pytest
from stored import save_parent, save_record

from team_mind_mcp.storage import StorageAdapter

PAGE = "file:///page.md"


class Document(NamedTuple):
    """The ids of a stored document and of its segments that aren't hidden."""

    parent: int
    last: int
    first: int


@pytest.fixture
def document(storage: StorageAdapter) -> Document:
    """A document with two segments, and two hidden ones with other scores.

    The segments are not in the order of their URIs. Another document has one too.
    """
    other = save_parent(storage, "file:///other.md")
    parent = save_parent(storage, PAGE, {"title": "Page"})
    last = save_record(
        storage, f"{PAGE}#9", {"text": "End"}, parent_id=parent, starting_score=4.0
    )
    save_record(storage, "file:///other.md#1", parent_id=other, starting_score=3.0)
    for number, score in enumerate([5.0, -5.0, -5.0], start=2):
        hidden = save_record(
            storage, f"{PAGE}#{number}", parent_id=parent, starting_score=score
        )
        storage.update_weight(hidden, signal=0, tombstone=True)
    first = save_record(
        storage, f"{PAGE}#1", {"text": "Start"}, parent_id=parent, starting_score=1.0
    )
    return Document(parent, last, first)


@pytest.fixture
def without_segments(storage: StorageAdapter, request: pytest.FixtureRequest) -> int:
    """A stored record that has no segment to show."""
    if request.param == "standalone record":
        return save_record(storage, PAGE, {"title": "Page"}, record_type="document")
    parent = save_parent(storage, PAGE, {"title": "Page"})
    if request.param == "document with a hidden segment":
        hidden = save_record(storage, parent_id=parent, starting_score=3.0)
        storage.update_weight(hidden, signal=0, tombstone=True)
    return parent


nothing_to_show = pytest.mark.parametrize(
    "without_segments",
    ["standalone record", "document", "document with a hidden segment"],
    indirect=True,
)


@pytest.mark.parametrize("asked", ["parent", "last", "first"])
def test_a_document_comes_with_its_segments(
    storage: StorageAdapter, document: Document, asked: str
) -> None:
    """
    STORY-005 / AC-001: A document's id returns it with its segments
    STORY-005 / AC-002: so does the id of any of its segments
    STORY-005 / AC-004: a hidden segment is left out, also from the score
    STORY-005 / AC-005: the document has their average score and their number
    STORY-010: the segments are in the order in which they were saved
    """
    # Given a document with segments, some of them hidden
    # When it is asked for by its own id or a segment's
    found = storage.get_document_with_segments(getattr(document, asked))

    # Then all that isn't hidden is returned, in order
    assert found == {
        "parent": {
            "id": document.parent,
            "uri": PAGE,
            "plugin": "notes",
            "record_type": "document",
            "metadata": {"title": "Page"},
            "aggregate_score": 2.5,
            "segment_count": 2,
            "tombstoned": False,
        },
        "segments": [
            {
                "id": document.last,
                "uri": f"{PAGE}#9",
                "record_type": "note",
                "metadata": {"text": "End"},
                "usage_score": 4.0,
            },
            {
                "id": document.first,
                "uri": f"{PAGE}#1",
                "record_type": "note",
                "metadata": {"text": "Start"},
                "usage_score": 1.0,
            },
        ],
    }


@nothing_to_show
def test_a_document_without_segments_comes_alone(
    storage: StorageAdapter, without_segments: int
) -> None:
    """
    STORY-005 / AC-003: A standalone record has no segments and no combined score
    STORY-005 / AC-005: nor has a document whose segments are all hidden
    """
    assert storage.get_document_with_segments(without_segments) == {
        "parent": {
            "id": without_segments,
            "uri": PAGE,
            "plugin": "notes",
            "record_type": "document",
            "metadata": {"title": "Page"},
            "aggregate_score": None,
            "segment_count": 0,
            "tombstoned": False,
        },
        "segments": [],
    }


def test_an_unknown_document_is_an_error(storage: StorageAdapter) -> None:
    """STORY-005 / AC-006: An unknown id is an error"""
    with pytest.raises(ValueError, match="No document with id=9999"):
        storage.get_document_with_segments(9999)


def test_the_scores_of_the_segments_are_combined(
    storage: StorageAdapter, document: Document
) -> None:
    """
    STORY-006 / AC-001: The answer names the document and has each combined score
    STORY-006 / AC-002: their average
    STORY-006 / AC-003: how many there are
    STORY-006 / AC-004: the lowest and the highest
    STORY-006 / AC-006: and a hidden segment counts for none of these
    """
    # Given a document with segments that score 4 and 1, and hidden ones beyond that
    # When their scores are combined, then only those two count
    assert storage.get_parent_aggregate_score(document.parent) == {
        "parent_id": document.parent,
        "aggregate_score": 2.5,
        "segment_count": 2,
        "min_score": 1.0,
        "max_score": 4.0,
    }


@nothing_to_show
def test_without_segments_there_is_no_combined_score(
    storage: StorageAdapter, without_segments: int
) -> None:
    """STORY-006 / AC-005: No segments, or only hidden ones, have no score"""
    assert storage.get_parent_aggregate_score(without_segments) == {
        "parent_id": without_segments,
        "aggregate_score": None,
        "segment_count": 0,
        "min_score": None,
        "max_score": None,
    }
