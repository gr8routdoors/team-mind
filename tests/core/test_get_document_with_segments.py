"""
SPEC-011 / STORY-005: Get Document with Segments
SPEC-011 / STORY-006: Aggregate Parent Scoring
SPEC-011 / STORY-010: Segment Ordering
"""

from typing import NamedTuple

import pytest
from stored import hide, keep_text, save_parent, save_record

from team_mind_mcp.storage import Document, Segment, StorageAdapter

PAGE = "file:///page.md"


class SavedIds(NamedTuple):
    """The ids of a stored document and of its segments that aren't hidden."""

    parent: int
    last: int
    first: int


@pytest.fixture
async def document(storage: StorageAdapter) -> SavedIds:
    """A document with two segments, and two hidden ones with other scores.

    The segments are not in the order of their URIs. Another document has one too.
    """
    other = await save_parent(storage, "file:///other.md")
    parent = await save_parent(storage, PAGE, {"title": "Page"})
    last = await save_record(
        storage, f"{PAGE}#9", {"text": "End"}, parent_id=parent, starting_score=4.0
    )
    await save_record(
        storage, "file:///other.md#1", parent_id=other, starting_score=3.0
    )
    for number, score in enumerate([5.0, -5.0, -5.0], start=2):
        hidden = await save_record(
            storage, f"{PAGE}#{number}", parent_id=parent, starting_score=score
        )
        await hide(storage, hidden)
    first = await save_record(
        storage, f"{PAGE}#1", {"text": "Start"}, parent_id=parent, starting_score=1.0
    )
    return SavedIds(parent, last, first)


@pytest.fixture
async def without_segments(
    storage: StorageAdapter, request: pytest.FixtureRequest
) -> int:
    """A stored record that has no segment to show."""
    if request.param == "standalone record":
        return await save_record(
            storage, PAGE, {"title": "Page"}, record_type="document"
        )
    parent = await save_parent(storage, PAGE, {"title": "Page"})
    if request.param == "document with a hidden segment":
        hidden = await save_record(storage, parent_id=parent, starting_score=3.0)
        await hide(storage, hidden)
    return parent


nothing_to_show = pytest.mark.parametrize(
    "without_segments",
    ["standalone record", "document", "document with a hidden segment"],
    indirect=True,
)


@pytest.mark.parametrize("asked", [PAGE, f"{PAGE}#9", f"{PAGE}#1", f"{PAGE}#2"])
async def test_a_document_comes_with_its_segments(
    storage: StorageAdapter, document: SavedIds, asked: str
) -> None:
    """
    STORY-005 / AC-001: A document is returned with its segments
    STORY-005 / AC-002: so is the document of any of its segments
    STORY-005 / AC-004: a hidden segment is left out, also from the score
    STORY-005 / AC-005: the document has their average score
    STORY-010: the segments are in the order in which they were saved
    """
    # Given a document with segments, some of them hidden
    # When it is asked for by its own URI or a segment's
    [found] = await storage.documents_at(asked)

    # Then all that isn't hidden is returned, in order
    assert found == Document(
        id=document.parent,
        uri=PAGE,
        plugin="notes",
        record_type="document",
        metadata={"title": "Page"},
        sent_text=None,
        is_hidden=False,
        segments=[
            Segment(
                id=document.last,
                uri=f"{PAGE}#9",
                record_type="note",
                metadata={"text": "End"},
                score=4.0,
            ),
            Segment(
                id=document.first,
                uri=f"{PAGE}#1",
                record_type="note",
                metadata={"text": "Start"},
                score=1.0,
            ),
        ],
    )
    assert found.average_score == 2.5


@nothing_to_show
async def test_a_document_without_segments_comes_alone(
    storage: StorageAdapter, without_segments: int
) -> None:
    """
    STORY-005 / AC-003: A standalone record has no segments and no combined score
    STORY-005 / AC-005: nor has a document whose segments are all hidden
    """
    [found] = await storage.documents_at(PAGE)
    assert (found.id, found.metadata) == (without_segments, {"title": "Page"})
    assert found.segments == []
    assert found.average_score is None


async def test_everything_under_a_uri_is_returned_once_and_oldest_first(
    storage: StorageAdapter,
) -> None:
    # Given a hidden record and a document under one URI, with a segment there too
    note = await save_record(storage, PAGE)
    await hide(storage, note)
    parent = await save_parent(storage, PAGE)
    await save_record(storage, PAGE, record_type="part", parent_id=parent)

    # When that URI is asked for, then both are there, and the hidden one says so
    found = await storage.documents_at(PAGE)
    assert [(each.id, each.is_hidden) for each in found] == [
        (note, True),
        (parent, False),
    ]


async def test_a_text_that_was_sent_in_is_apart_from_the_metadata(
    storage: StorageAdapter,
) -> None:
    # Given a document with the text that was sent in for it
    await save_parent(storage, PAGE, {"title": "Page"})
    await keep_text(storage, PAGE, "notes", "Sent")

    # When it is read, then the text is not among its metadata
    [found] = await storage.documents_at(PAGE)
    assert (found.sent_text, found.metadata) == ("Sent", {"title": "Page"})


async def test_nothing_is_found_under_an_unknown_uri(storage: StorageAdapter) -> None:
    """STORY-005 / AC-006: What isn't stored can't be read"""
    await save_record(storage, PAGE)
    assert await storage.documents_at("file:///none.md") == []
