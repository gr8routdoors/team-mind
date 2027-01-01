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

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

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
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.toolkit import write_record

Save = Callable[..., int]


def save_with_vector(storage: StorageAdapter, uri: str, **fields: Any) -> int:
    return storage.save_payload(uri, vector=ANY_VECTOR, **fields)


def save_without_vector(storage: StorageAdapter, uri: str, **fields: Any) -> int:
    return storage.save_metadata_record(uri, **fields)


def save_document(storage: StorageAdapter, uri: str, **fields: Any) -> int:
    return storage.save_parent(uri, **fields)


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
def test_a_record_is_stored_with_all_it_is_given(
    storage: StorageAdapter, save: Save, parts: Parts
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
    save_record(storage, "note://other")
    given: dict[str, Any] = {
        "uri": "note://1",
        "plugin": "recipes",
        "record_type": "recipe",
        "metadata": {"author": "Ada", "tags": ["a", "b"], "size": {"cm": 1.5}},
        "content_hash": "abc123",
        "plugin_version": "1.2.3",
        "semantic_type": "cooking",
        "media_type": "text/markdown",
    }

    # When a record is saved
    saved = save(storage, **given)

    # Then it is stored under the id that was returned, with the parts it should have
    assert read_record(storage, saved) == StoredRecord(saved, parent_id=None, **given)
    assert count_parts(storage, saved) == parts


@all_ways
def test_a_record_has_defaults_for_what_it_is_not_given(
    storage: StorageAdapter, save: Save, parts: Parts
) -> None:
    """
    SPEC-011 / STORY-002 / AC-005: Optional Fields Have Defaults
    SPEC-011 / STORY-003 / AC-001, AC-004: No Parent unless One Is Given
    """
    # When a record is saved with no more than it needs
    needed: dict[str, Any] = {"plugin": "notes", "record_type": "note", "metadata": {}}
    saved = save(storage, "note://1", **needed)

    # Then it has neither a hash nor a parent, and the lowest version
    assert read_record(storage, saved) == StoredRecord(
        saved,
        uri="note://1",
        content_hash=None,
        plugin_version="0.0.0",
        semantic_type="",
        media_type="",
        parent_id=None,
        **needed,
    )
    assert count_parts(storage, saved) == parts


@pytest.mark.parametrize("missing", ["plugin", "record_type"])
@record_ways
def test_a_record_needs_a_plugin_and_a_record_type(
    storage: StorageAdapter, save: Save, missing: str
) -> None:
    """SPEC-002 / STORY-002 / AC-003: Save Payload Requires Plugin and Record Type"""
    # Given all that a record needs but one thing
    needed: dict[str, Any] = {"plugin": "notes", "record_type": "note", "metadata": {}}
    del needed[missing]

    # When it is saved, then the error names what is missing, and nothing is stored
    with pytest.raises(TypeError, match=f"'{missing}'"):
        save(storage, "note://1", **needed)
    assert count_parts(storage) == NOTHING


def test_a_record_keeps_its_vector(storage: StorageAdapter) -> None:
    """SPEC-001 / STORY-002 / AC-003: Save Payload"""
    # When two records are saved with different vectors
    first = save_record(storage, near=vector(0.1, 0.2))
    second = save_record(storage, near=vector(0.3))

    # Then each has its own
    assert read_vector(storage, first) == pytest.approx(vector(0.1, 0.2))
    assert read_vector(storage, second) == pytest.approx(vector(0.3))


# --- Its parent ---


@record_ways
def test_a_segment_is_stored_with_its_parent(
    storage: StorageAdapter, save: Save
) -> None:
    """SPEC-011 / STORY-003 / AC-003: The Parent Is Stored if It Exists"""
    # Given two documents
    save_parent(storage, "file:///other.md")
    parent = save_parent(storage, "file:///page.md")

    # When a record is saved as a segment of the second
    segment = save(
        storage,
        "file:///page.md#1",
        plugin="notes",
        record_type="note",
        metadata={},
        parent_id=parent,
    )

    # Then that one is its parent
    assert read_record(storage, segment).parent_id == parent


@record_ways
def test_a_segment_of_an_unknown_document_is_refused(
    storage: StorageAdapter, save: Save
) -> None:
    """SPEC-011 / STORY-003 / AC-002: An Unknown Parent Is an Error"""
    # When a record is saved as a segment of a document that isn't there
    with pytest.raises(ValueError, match="No document with id=9999"):
        save(
            storage,
            "file:///page.md#1",
            plugin="notes",
            record_type="note",
            metadata={},
            parent_id=9999,
        )

    # Then nothing is stored
    assert count_parts(storage) == NOTHING


# --- Its weight ---


@pytest.mark.parametrize(
    ("given", "score", "half_life_days"),
    [
        pytest.param({}, 0.0, None, id="nothing given"),
        pytest.param({"initial_score": 0.8}, 0.8, None, id="a starting score"),
        pytest.param({"decay_half_life_days": 30.0}, 0.0, 30.0, id="a half-life"),
    ],
)
@record_ways
def test_a_new_record_has_a_weight_without_ratings(
    storage: StorageAdapter,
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
    record = save(
        storage, "note://1", plugin="notes", record_type="note", metadata={}, **given
    )

    # Then its weight is what was given, which doesn't count as a rating
    weight = read_weight(storage, record)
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


def test_a_record_does_not_fade_unless_its_type_says_so(
    storage: StorageAdapter,
) -> None:
    """
    SPEC-004 / STORY-004 / AC-001: Field Exists and Defaults to None
    SPEC-004 / STORY-004 / AC-003: Backward Compatible
    """
    # Given a record type that says nothing about how fast its records age
    note = RecordTypeSpec("note", "A note.", {"type": "object"}, plugin="notes")

    # When a record of that type is written, then it has no half-life
    record = write_record(storage, "note", {}, "note://1", spec=note)
    assert read_weight(storage, record).decay_half_life_days is None
