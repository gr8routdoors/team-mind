"""
SPEC-012 / STORY-002: Canonical validated write path (write_record toolkit)
"""

import dataclasses
from typing import Any

import pytest
from stored import (
    NOTHING,
    WHOLE_RECORD,
    Parts,
    count_parts,
    find_uris,
    hide,
    make_older,
    rate,
    read_record,
    read_records,
    read_vector,
    read_weight,
    save_parent,
)

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.plugins import RecordTypeSpec
from team_mind_mcp.storage import SearchFilters
from team_mind_mcp.storage.sqlite import writes
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.toolkit import RecordValidationError, write_record

WITHOUT_VECTOR = Parts(documents=1, vectors=0, weights=1)


def record_type(
    name: str = "fact",
    *,
    requires: str = "summary",
    embeds: bool = True,
    default_reliability: float | None = None,
    half_life_days: float | None = None,
) -> RecordTypeSpec:
    """A record type of the plugin ``notes`` with one required text.

    Its records are found by that text if it ``embeds``, and have no vector if not.
    """
    return RecordTypeSpec(
        name=name,
        description="For a test.",
        schema={
            "type": "object",
            "properties": {requires: {"type": "string"}},
            "required": [requires],
        },
        plugin="notes",
        default_reliability=default_reliability,
        decay_half_life_days=half_life_days,
        embed_source=[requires] if embeds else None,
    )


FACT = record_type()

# An update takes another way through the code for a type without vectors.
with_and_without_vector = pytest.mark.parametrize(
    "embeds", [True, False], ids=["with a vector", "without a vector"]
)


# --- Writing a new record ---


async def test_a_valid_payload_is_stored_as_it_is(records: SqliteRecordStore) -> None:
    """
    AC-001: Valid payload is written with vector and metadata 1:1
    AC-007: First write inserts
    """
    # Given a record type that embeds its summary
    # When a payload that fits it is written
    summary = "the quarterly numbers look strong"
    payload = {"summary": summary, "quarter": 3}
    record = await write_record(records, "fact", payload, "note://1", spec=FACT)

    # Then it is stored as it is, as one new record with all its parts
    [stored] = read_records(records)
    assert (stored.id, stored.uri, stored.metadata) == (record, "note://1", payload)
    assert (stored.plugin, stored.record_type) == ("notes", "fact")
    assert count_parts(records) == WHOLE_RECORD

    # And a search for its summary finds it
    assert read_vector(records, record) == pytest.approx(embed_text(summary))
    assert await find_uris(records, near=embed_text(summary)) == ["note://1"]


async def test_an_invalid_payload_writes_nothing(records: SqliteRecordStore) -> None:
    """AC-002: Invalid payload writes nothing"""
    # Given a record type that requires a summary
    # When a payload without one is written, then the error says what is missing
    with pytest.raises(RecordValidationError) as refusal:
        await write_record(records, "fact", {"other": 1}, "note://1", spec=FACT)
    assert refusal.value.errors == ["'summary' is a required property"]

    # And nothing was written
    assert count_parts(records) == NOTHING


async def test_a_type_without_embed_source_gets_no_vector(
    records: SqliteRecordStore,
) -> None:
    """AC-003: No embed_source means metadata only, and no vector"""
    # Given a record type without an embed_source
    spec = record_type(requires="name", embeds=False)

    # When two records of it are written
    first = await write_record(records, "fact", {"name": "one"}, "note://1", spec=spec)
    await write_record(records, "fact", {"name": "two"}, "note://2", spec=spec)

    # Then they have no vector
    assert count_parts(records, first) == WITHOUT_VECTOR

    # And each can be found by its metadata
    [found] = await records.find_best_rated(
        limit=5, filters=SearchFilters(metadata={"name": "one"})
    )
    assert (found.id, found.metadata) == (first, {"name": "one"})


@pytest.mark.parametrize(
    ("hint", "default", "score"),
    [
        pytest.param(0.8, 0.5, 0.8, id="AC-004 the hint wins"),
        pytest.param(None, 0.5, 0.5, id="AC-005 the default of the type"),
        pytest.param(None, None, 0.0, id="AC-006 neither"),
        pytest.param(0, 0.5, 0.0, id="the lowest hint"),
        pytest.param(1, 0.5, 1.0, id="the highest hint"),
    ],
)
async def test_the_reliability_is_the_starting_score(
    records: SqliteRecordStore, hint: float | None, default: float | None, score: float
) -> None:
    """
    AC-004: reliability_hint wins the ladder
    AC-005: default_reliability used when no hint
    AC-006: Platform default 0.0 when neither given
    """
    # Given a record type that may have a default reliability
    spec = record_type(default_reliability=default)

    # When a record is written, with a hint or without one
    record = await write_record(
        records,
        "fact",
        {"summary": "a sound fact"},
        "note://1",
        spec=spec,
        reliability_hint=hint,
    )

    # Then its score starts at the first of the two that is given, or at zero
    assert read_weight(records, record).usage_score == score


@pytest.mark.parametrize(
    ("hint", "default", "named"),
    [
        (-0.1, None, "reliability_hint"),
        (1.1, 0.5, "reliability_hint"),
        (float("nan"), None, "reliability_hint"),
        (None, 50, "default_reliability"),
    ],
)
async def test_a_reliability_outside_the_range_writes_nothing(
    records: SqliteRecordStore, hint: float | None, default: float | None, named: str
) -> None:
    # Given a payload that fits its record type
    spec = record_type(default_reliability=default)

    # When it is written with a hint or a default that is out of range
    with pytest.raises(ValueError, match=f"{named} has to be a number from 0.0 to 1.0"):
        await write_record(
            records,
            "fact",
            {"summary": "a sound fact"},
            "note://1",
            spec=spec,
            reliability_hint=hint,
        )

    # Then nothing was written
    assert count_parts(records) == NOTHING


async def test_a_payload_may_have_a_uri_of_its_own(records: SqliteRecordStore) -> None:
    """AC-009: Payload key `uri` stays namespaced under metadata"""
    # Given a payload with a field that is named like one of the record's own
    payload = {"summary": "has a uri key", "uri": "x"}

    # When it is written
    record = await write_record(records, "fact", payload, "note://1", spec=FACT)

    # Then the two stay apart
    stored = read_record(records, record)
    assert stored.metadata["uri"] == "x"
    assert stored.uri == "note://1"


async def test_a_vector_made_beforehand_is_stored_as_it_is(
    records: SqliteRecordStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a plugin that already made the vector, and a model that is gone
    made = embed_text("Made in a batch.")
    monkeypatch.setenv("TEAM_MIND_MODEL_DIR", "/nowhere")

    # When it writes the record with that vector
    record = await write_record(
        records,
        "fact",
        {"summary": "Another text."},
        "note://1",
        spec=FACT,
        vector=made,
    )

    # Then the vector is stored, and nothing was embedded again
    assert read_vector(records, record) == pytest.approx(made)


async def test_what_is_left_out_is_stored_as_empty(records: SqliteRecordStore) -> None:
    # When a record is written without a version, a type or a parent
    record = await write_record(
        records, "fact", {"summary": "x"}, "note://1", spec=FACT
    )

    # Then the documented defaults are stored
    stored = read_record(records, record)
    assert stored.plugin_version == "0.0.0"
    assert (stored.semantic_type, stored.media_type) == ("", "")
    assert stored.parent_id is None


# --- Writing a record again ---


async def test_a_changed_payload_updates_the_record(records: SqliteRecordStore) -> None:
    """AC-008: Re-write with changed payload updates in place"""
    # Given a record that was rated
    record = await write_record(
        records,
        "fact",
        {"summary": "version one"},
        "note://1",
        spec=FACT,
        reliability_hint=0.7,
    )
    await rate(records, record, 3)
    earned = read_weight(records, record)

    # When another payload is written for the same URI and record type
    changed = {"summary": "version two — changed"}
    updated = await write_record(records, "fact", changed, "note://1", spec=FACT)

    # Then it is still one record, with the new payload and the vector of its text
    assert updated == record
    assert count_parts(records) == WHOLE_RECORD
    assert read_record(records, record).metadata == changed
    assert read_vector(records, record) == pytest.approx(embed_text(changed["summary"]))

    # And it keeps the weight that it earned
    assert read_weight(records, record) == earned


async def test_each_record_type_has_a_record_of_its_own(
    records: SqliteRecordStore,
) -> None:
    # Given a plugin that wrote two record types for one URI
    types = {name: record_type(name, requires=name) for name in ("metrics", "strawman")}
    ids = {
        name: await write_record(records, name, {name: "v1"}, "note://1", spec=spec)
        for name, spec in types.items()
    }

    # When both are written again
    for name, spec in types.items():
        await write_record(records, name, {name: "v2"}, "note://1", spec=spec)

    # Then each updated its own record
    assert {stored.id: stored.metadata for stored in read_records(records)} == {
        ids["metrics"]: {"metrics": "v2"},
        ids["strawman"]: {"strawman": "v2"},
    }


async def test_segments_with_their_own_uris_are_records_of_their_own(
    records: SqliteRecordStore,
) -> None:
    # Given a document
    await write_record(records, "fact", {"summary": "all"}, "note://1", spec=FACT)

    # When segments with URIs of their own are written
    for part in ("part 0", "part 1"):
        uri = f"note://1#{part}"
        await write_record(records, "fact", {"summary": part}, uri, spec=FACT)

    # Then each is a record of its own, and the document is untouched
    stored = [record.metadata["summary"] for record in read_records(records)]
    assert stored == ["all", "part 0", "part 1"]


@with_and_without_vector
async def test_an_update_changes_only_the_details_it_is_given(
    records: SqliteRecordStore, *, embeds: bool
) -> None:
    # Given a record written by version 1.0.0 of a plugin
    spec = record_type(embeds=embeds)
    record = await write_record(
        records,
        "fact",
        {"summary": "old"},
        "note://1",
        spec=spec,
        plugin_version="1.0.0",
        semantic_type="meeting",
        media_type="text/plain",
    )

    # When version 2.0.0 writes it again, and names only a media type
    await write_record(
        records,
        "fact",
        {"summary": "new"},
        "note://1",
        spec=spec,
        plugin_version="2.0.0",
        media_type="text/markdown",
    )

    # Then it has the new version and media type, and still its semantic type
    stored = read_record(records, record)
    assert stored.plugin_version == "2.0.0"
    assert stored.media_type == "text/markdown"
    assert stored.semantic_type == "meeting"


# --- The half-life that a record type declares ---


@with_and_without_vector
async def test_a_record_gets_the_half_life_of_its_type(
    records: SqliteRecordStore, *, embeds: bool
) -> None:
    # Given a record type with a half-life of 30 days
    spec = record_type(embeds=embeds, half_life_days=30)

    # When a record of it is written, then it has that half-life
    record = await write_record(
        records, "fact", {"summary": "fades"}, "note://1", spec=spec
    )
    assert read_weight(records, record).decay_half_life_days == 30


@with_and_without_vector
@pytest.mark.parametrize(("before", "after"), [(30, 7), (None, 7), (30, None)])
async def test_an_update_takes_the_new_half_life_and_keeps_the_rest(
    records: SqliteRecordStore,
    before: float | None,
    after: float | None,
    *,
    embeds: bool,
) -> None:
    # Given an old record with a rating, which is hidden
    spec = record_type(embeds=embeds, half_life_days=before)
    record = await write_record(
        records, "fact", {"summary": "v1"}, "note://1", spec=spec
    )
    await rate(records, record, 4)
    await hide(records, record)
    make_older(records, record, days=2000)
    earned = read_weight(records, record)
    assert earned.decay_half_life_days == before

    # When its type gets another half-life, and it is written again
    spec = record_type(embeds=embeds, half_life_days=after)
    await write_record(records, "fact", {"summary": "v2"}, "note://1", spec=spec)

    # Then it has the new half-life, and the rest of its weight is the same
    kept = dataclasses.replace(earned, decay_half_life_days=after)
    assert read_weight(records, record) == kept


async def test_an_update_that_fails_halfway_changes_nothing(
    records: SqliteRecordStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a record, and a store that fails at the last step of an update
    record = await write_record(
        records, "fact", {"summary": "v1"}, "note://1", spec=FACT
    )

    def fail(*_: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(writes, "change_half_life", fail)

    # When the record is written again
    with pytest.raises(RuntimeError, match="disk full"):
        await write_record(records, "fact", {"summary": "v2"}, "note://1", spec=FACT)

    # Then it is as it was, and so is its vector
    assert read_record(records, record).metadata == {"summary": "v1"}
    assert read_vector(records, record) == pytest.approx(embed_text("v1"))


# --- Vectors that come and go ---


async def test_a_record_gets_a_vector_when_its_type_begins_to_embed(
    records: SqliteRecordStore,
) -> None:
    # Given a record of a type without vectors
    payload = {"summary": "payments service"}
    spec = record_type(embeds=False)
    record = await write_record(records, "fact", payload, "note://1", spec=spec)
    assert count_parts(records, record) == WITHOUT_VECTOR

    # When its type embeds the summary, and the same payload is written again
    await write_record(records, "fact", payload, "note://1", spec=FACT)

    # Then it has the vector of its summary
    vector = read_vector(records, record)
    assert vector == pytest.approx(embed_text("payments service"))


async def test_a_record_loses_its_vector_when_its_type_stops_embedding(
    records: SqliteRecordStore,
) -> None:
    # Given a record with a vector
    record = await write_record(
        records, "fact", {"summary": "old"}, "note://1", spec=FACT
    )
    assert count_parts(records, record) == WHOLE_RECORD

    # When its type no longer embeds, and it is written again
    spec = record_type(embeds=False)
    await write_record(records, "fact", {"summary": "new"}, "note://1", spec=spec)

    # Then no vector of the old text can be found any more
    assert count_parts(records, record) == WITHOUT_VECTOR


# --- The parent of a segment ---


async def test_a_segment_moves_to_the_parent_it_is_given(
    records: SqliteRecordStore,
) -> None:
    # Given a segment of one document, and another document
    old = await save_parent(records, "note://old")
    new = await save_parent(records, "note://new")
    write: dict[str, Any] = {"uri": "note://part", "spec": FACT}
    segment = await write_record(
        records, "fact", {"summary": "a"}, parent_id=old, **write
    )
    assert read_record(records, segment).parent_id == old

    # When it is written again for the other document, then it belongs to that one
    await write_record(records, "fact", {"summary": "b"}, parent_id=new, **write)
    assert read_record(records, segment).parent_id == new

    # And when it is written without a parent, then it stays there
    await write_record(records, "fact", {"summary": "c"}, **write)
    assert read_record(records, segment).parent_id == new


@with_and_without_vector
async def test_an_impossible_parent_is_refused(
    records: SqliteRecordStore, *, embeds: bool
) -> None:
    # Given a record
    spec = record_type(embeds=embeds)
    record = await write_record(
        records, "fact", {"summary": "a"}, "note://1", spec=spec
    )

    # When it is written again under a parent that doesn't exist, or under itself
    for parent in (record + 100, record):
        with pytest.raises(ValueError, match=f"id={parent}"):
            await write_record(
                records,
                "fact",
                {"summary": "b"},
                "note://1",
                spec=spec,
                parent_id=parent,
            )

    # Then nothing changed
    stored = read_record(records, record)
    assert (stored.metadata, stored.parent_id) == ({"summary": "a"}, None)
