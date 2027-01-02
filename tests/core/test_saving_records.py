"""
What a store keeps of a record, whichever way it is saved.

SPEC-001 / STORY-002: Embedded Storage Engine
SPEC-002 / STORY-002: Plugin and Record Type of a Record
SPEC-004 / STORY-002: A Weight for Each Record
SPEC-004 / STORY-004: Decay Policy of a Record Type
SPEC-007 / STORY-003: Starting Score
SPEC-011 / STORY-002: Save a Parent Document
SPEC-011 / STORY-003: Save a Segment with Its Parent
SPEC-012 / STORY-002: Save a Record without a Vector
"""

from dataclasses import astuple
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import pytest
from stored import (
    ANY_VECTOR,
    NOTHING,
    WHOLE_RECORD,
    Parts,
    StoredRecord,
    StoredWeight,
    count_parts,
    read_record,
    read_vector,
    read_weight,
    save_parent,
    save_record,
    vector,
)

from team_mind_mcp.plugins import RecordTypeSpec
from team_mind_mcp.storage import (
    DocumentDraft,
    RecordDraft,
    RecordKey,
    RecordNotFoundError,
    RecordStore,
    SourceDraft,
)
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.toolkit import write_record

KEY = RecordKey("note://1", "notes", "note")


class Save(Protocol):
    """Saves what it is given in one of the ways that there are, and returns its id."""

    async def __call__(
        self, records: RecordStore, key: RecordKey, **fields: Any
    ) -> int: ...


async def save_with_vector(records: RecordStore, key: RecordKey, **fields: Any) -> int:
    saved = await records.save(RecordDraft(key=key, vector=ANY_VECTOR, **fields))
    return saved.id


async def save_without_vector(
    records: RecordStore, key: RecordKey, **fields: Any
) -> int:
    saved = await records.save(RecordDraft(key=key, **fields))
    return saved.id


async def save_document(records: RecordStore, key: RecordKey, **fields: Any) -> int:
    document = DocumentDraft(key=key, **fields)
    nothing = await records.find_source(key)
    saved = await records.replace_source(
        SourceDraft(document, segments=[]), replacing=nothing.revision
    )
    return saved.document_id


record_ways = pytest.mark.parametrize(
    "save",
    [
        pytest.param(save_with_vector, id="with a vector"),
        pytest.param(save_without_vector, id="without a vector"),
    ],
)
all_ways = pytest.mark.parametrize(
    ("save", "parts"),
    [
        pytest.param(save_with_vector, WHOLE_RECORD, id="with a vector"),
        pytest.param(
            save_without_vector, Parts(documents=1, weights=1), id="without a vector"
        ),
        pytest.param(save_document, Parts(documents=1), id="document with segments"),
    ],
)


# --- The record itself ---


@all_ways
async def test_a_record_is_stored_with_all_it_is_given(
    records: SqliteRecordStore, save: Save, parts: Parts
) -> None:
    """
    SPEC-001 / STORY-002 / AC-003: Save Payload
    SPEC-002 / STORY-002 / AC-004: Saved Record Contains Plugin and Record Type
    SPEC-004 / STORY-002 / AC-002: A Weight for Each Record but No Parent
    SPEC-011 / STORY-002 / AC-001, AC-002, AC-006: A Parent Is a Record of Its Own
    SPEC-011 / STORY-002 / AC-003, AC-004: It Has Neither a Vector nor a Weight
    SPEC-011 / STORY-002 / AC-005: Optional Fields Are Stored
    SPEC-012 / STORY-002 / AC-003: No Vector for a Record That Has Only Metadata
    """
    # Given a store that isn't empty, and everything that a record can be given
    await save_record(records, "note://other")
    key = RecordKey("note://1", "recipes", "recipe")
    given: dict[str, Any] = {
        "metadata": {"author": "Ada", "tags": ["a", "b"], "size": {"cm": 1.5}},
        "content_hash": "abc123",
        "plugin_version": "1.2.3",
        "semantic_type": "cooking",
        "media_type": "text/markdown",
    }

    # When a record is saved
    saved = await save(records, key, **given)

    # Then it is stored under the id that was returned, with the parts it should have
    assert read_record(records, saved) == StoredRecord(
        saved, *astuple(key), parent_id=None, **given
    )
    assert count_parts(records, saved) == parts


@all_ways
async def test_a_record_has_defaults_for_what_it_is_not_given(
    records: SqliteRecordStore, save: Save, parts: Parts
) -> None:
    """
    SPEC-011 / STORY-002 / AC-005: Optional Fields Have Defaults
    SPEC-011 / STORY-003 / AC-001, AC-004: No Parent unless One Is Given
    """
    # When a record is saved with no more than it needs
    saved = await save(records, KEY, metadata={}, content_hash="abc123")

    # Then it has neither types nor a parent, and the lowest version
    assert read_record(records, saved) == StoredRecord(
        saved,
        *astuple(KEY),
        metadata={},
        content_hash="abc123",
        plugin_version="0.0.0",
        semantic_type="",
        media_type="",
        parent_id=None,
    )
    assert count_parts(records, saved) == parts


async def test_a_record_keeps_its_vector(records: SqliteRecordStore) -> None:
    """SPEC-001 / STORY-002 / AC-003: Save Payload"""
    # When two records are saved with different vectors
    first = await save_record(records, near=vector(0.1, 0.2))
    second = await save_record(records, "note://2", near=vector(0.3))

    # Then each has its own
    assert read_vector(records, first) == pytest.approx(vector(0.1, 0.2))
    assert read_vector(records, second) == pytest.approx(vector(0.3))


# --- Its parent ---


@record_ways
async def test_a_segment_is_stored_with_its_parent(
    records: SqliteRecordStore, save: Save
) -> None:
    """SPEC-011 / STORY-003 / AC-003: The Parent Is Stored if It Exists"""
    # Given two documents
    await save_parent(records, "file:///other.md")
    parent = await save_parent(records, "file:///page.md")

    # When a record is saved as a segment of the second
    segment = await save(records, KEY, metadata={}, content_hash="", parent_id=parent)

    # Then that one is its parent
    assert read_record(records, segment).parent_id == parent


@record_ways
async def test_a_segment_of_an_unknown_document_is_refused(
    records: SqliteRecordStore, save: Save
) -> None:
    """SPEC-011 / STORY-003 / AC-002: An Unknown Parent Is an Error"""
    # When a record is saved as a segment of a document that isn't there
    with pytest.raises(RecordNotFoundError, match="No document with id=9999"):
        await save(records, KEY, metadata={}, content_hash="", parent_id=9999)

    # Then nothing is stored
    assert count_parts(records) == NOTHING


# --- Its weight ---


@pytest.mark.parametrize(
    ("given", "score", "half_life_days"),
    [
        pytest.param({}, 0.0, None, id="nothing given"),
        pytest.param({"starting_score": 0.8}, 0.8, None, id="a starting score"),
        pytest.param({"half_life_days": 30.0}, 0.0, 30.0, id="a half-life"),
    ],
)
@record_ways
async def test_a_new_record_has_a_weight_without_ratings(
    records: SqliteRecordStore,
    save: Save,
    given: dict[str, float],
    score: float,
    half_life_days: float | None,
) -> None:
    """
    SPEC-004 / STORY-002 / AC-002: Weight Row Auto-Created on Save
    SPEC-004 / STORY-002 / AC-003: Decay Half-Life Passed In by the Writer
    SPEC-004 / STORY-002 / AC-004: No Half-Life Means Null Decay
    SPEC-007 / STORY-003 / AC-001: Default Initial Score Is Zero
    SPEC-007 / STORY-003 / AC-002: Custom Initial Score Seeds usage_score
    SPEC-007 / STORY-003 / AC-003: Signal Count Stays Zero
    """
    # When a record is saved
    record = await save(records, KEY, metadata={}, content_hash="", **given)

    # Then its weight is what was given, which doesn't count as a rating
    weight = read_weight(records, record)
    assert weight == StoredWeight(
        usage_score=score,
        signal_count=0,
        tombstoned=False,
        decay_half_life_days=half_life_days,
        created_at=weight.created_at,
        last_accessed=None,
    )

    # And its age counts from now
    created_at = datetime.fromisoformat(weight.created_at).replace(tzinfo=UTC)
    assert abs(datetime.now(UTC) - created_at) < timedelta(minutes=1)


async def test_a_record_does_not_fade_unless_its_type_says_so(
    records: SqliteRecordStore,
) -> None:
    """
    SPEC-004 / STORY-004 / AC-001: Field Exists and Defaults to None
    SPEC-004 / STORY-004 / AC-003: Backward Compatible
    """
    # Given a record type that says nothing about how fast its records age
    note = RecordTypeSpec("note", "A note.", {"type": "object"}, plugin="notes")

    # When a record of that type is written, then it has no half-life
    record = await write_record(records, "note", {}, "note://1", spec=note)
    assert read_weight(records, record).decay_half_life_days is None
