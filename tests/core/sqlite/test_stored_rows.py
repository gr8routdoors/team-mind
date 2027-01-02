"""
The rows that the SQLite store keeps of a record, whichever way it is saved.

What can be seen of them from outside is in ``tests/core/storage``.

SPEC-001 / STORY-002: Embedded Storage Engine
SPEC-002 / STORY-002: Plugin and Record Type of a Record
SPEC-004 / STORY-002: A Weight for Each Record
SPEC-004 / STORY-004: Decay Policy of a Record Type
SPEC-007 / STORY-003: Starting Score
SPEC-011 / STORY-002: Save a Parent Document
SPEC-012 / STORY-002: Save a Record without a Vector
"""

from dataclasses import astuple, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import pytest
from looking_inside import (
    WHOLE_RECORD,
    Parts,
    StoredRecord,
    StoredWeight,
    count_parts,
    read_record,
    read_records,
    read_vector,
    read_weight,
)
from stored import ANY_VECTOR, hide, rate, save_parent, save_record, vector

from team_mind_mcp.storage import (
    DocumentDraft,
    RecordDraft,
    RecordKey,
    RecordStore,
    SegmentDraft,
    SourceDraft,
)
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore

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


# --- What becomes of the rows later ---


async def test_an_update_changes_the_metadata_and_nothing_else(
    records: SqliteRecordStore,
) -> None:
    # Given a rated record
    record = await save_record(records, metadata={"version": 1}, starting_score=0.5)
    await rate(records, record, 5)
    before = read_record(records, record)
    weight = read_weight(records, record)

    # When it is saved again with other metadata, and without a starting score
    changed = {"version": 2, "new_field": True}
    again = await save_record(records, metadata=changed, near=vector(1.0))

    # Then it has the new metadata and vector, and the same id, address and weight
    assert again == record
    assert read_records(records) == [replace(before, metadata=changed)]
    assert read_weight(records, record) == weight
    assert read_vector(records, record) == vector(1.0)


async def test_a_deleted_document_leaves_no_row(records: SqliteRecordStore) -> None:
    # Given a document with a segment, and a record by itself
    parent = await save_parent(records, "file:///page.md")
    await save_record(records, "file:///page.md#1", parent_id=parent)
    other = await save_record(records)

    # When the document is deleted
    await records.delete(RecordKey("file:///page.md", "notes", "document"))

    # Then only the rows of the other record are left
    assert count_parts(records) == count_parts(records, other) == WHOLE_RECORD


async def test_a_segment_takes_over_the_row_of_the_feedback(
    records: SqliteRecordStore,
) -> None:
    # Given a document with a segment that is rated and hidden
    parent = await save_parent(records, "file:///page.md")
    old = await save_record(records, "file:///page.md#1", parent_id=parent)
    await rate(records, old, 4)
    await hide(records, old)
    given = read_weight(records, old)

    # When a new version takes that segment over
    document = DocumentDraft(
        key=RecordKey("file:///page.md", "notes", "document"),
        metadata={},
        content_hash="",
    )
    segment = RecordDraft(key=KEY, metadata={}, content_hash="", vector=ANY_VECTOR)
    stored = await records.find_source(document.key)
    saved = await records.replace_source(
        SourceDraft(document, [SegmentDraft(segment, takes_over=old)]),
        replacing=stored.revision,
    )

    # Then it has all of it, with the time of the last feedback, and is as old as it is
    [new] = saved.segment_ids
    weight = read_weight(records, new)
    assert weight == replace(given, created_at=weight.created_at)

    # And nothing is left of the old version
    assert count_parts(records) == Parts(documents=2, vectors=1, weights=1)


async def test_a_record_keeps_the_types_that_an_update_leaves_out(
    records: SqliteRecordStore,
) -> None:
    # Given a record with a semantic type, a media type and a plugin version
    draft = RecordDraft(
        key=KEY,
        metadata={},
        content_hash="",
        plugin_version="1.2.3",
        semantic_type="recipe",
        media_type="text/plain",
    )
    saved = await records.save(draft)
    before = read_record(records, saved.id)

    # When it is saved again without them, then it still has all three
    await records.save(RecordDraft(key=KEY, metadata={}, content_hash=""))
    assert read_record(records, saved.id) == before
