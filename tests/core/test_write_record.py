"""
SPEC-012 / STORY-002: Canonical validated write path (write_record toolkit).

One test per acceptance criterion (AC-001..AC-009). Storage-backed by in-memory
SQLite. Given/When/Then structure per project testing standards.
"""

import struct

import pytest

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.ingestion import IngestionContext
from team_mind_mcp.server import RecordTypeSpec
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.toolkit import RecordValidationError, write_record


@pytest.fixture
def storage():
    adapter = StorageAdapter(":memory:")
    adapter.initialize()
    yield adapter
    adapter.close()


def _count(adapter: StorageAdapter, table: str) -> int:
    return adapter._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _metadata(adapter: StorageAdapter, doc_id: int) -> dict:
    import json

    row = adapter._conn.execute(
        "SELECT metadata FROM documents WHERE id = ?", (doc_id,)
    ).fetchone()
    return json.loads(row[0])


def _embedding(adapter: StorageAdapter, doc_id: int) -> bytes | None:
    row = adapter._conn.execute(
        "SELECT embedding FROM vec_documents WHERE id = ?", (doc_id,)
    ).fetchone()
    return row[0] if row else None


def _packed(text: str) -> bytes:
    vector = embed_text(text)
    return struct.pack(f"{len(vector)}f", *vector)


def _usage_score(adapter: StorageAdapter, doc_id: int) -> float:
    row = adapter._conn.execute(
        "SELECT usage_score FROM doc_weights WHERE doc_id = ?", (doc_id,)
    ).fetchone()
    return row[0]


_DEFAULT_SCHEMA: dict = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
}


def _embed_spec(
    schema: dict | None = None,
    embed_source: list[str] | None = ["summary"],
    default_reliability: float | None = None,
) -> RecordTypeSpec:
    """A record type that (by default) embeds its `summary` field."""
    return RecordTypeSpec(
        name="fact",
        description="A refined fact.",
        schema=schema if schema is not None else _DEFAULT_SCHEMA,
        plugin="test_plugin",
        default_reliability=default_reliability,
        embed_source=embed_source,
    )


# AC-001: Valid payload is written with vector and metadata 1:1
def test_ac001_valid_payload_written_with_vector_and_metadata_1to1(storage):
    # Given a record type with a schema and embed_source = ["summary"]
    spec = _embed_spec()
    payload = {"summary": "the quarterly numbers look strong"}

    # When write_record is called with a payload that satisfies the schema
    doc_id = write_record(
        storage, "fact", payload, "uri://fact-1", "default", spec=spec
    )

    # Then the stored metadata equals the payload exactly (1:1)
    assert isinstance(doc_id, int)
    assert _metadata(storage, doc_id) == payload

    # And a vector was computed from the summary field (doc is vector-retrievable)
    assert _count(storage, "vec_documents") == 1
    results = storage.retrieve_by_vector_similarity(
        embed_text(payload["summary"]), limit=5
    )
    assert doc_id in [r["id"] for r in results]

    # And a weight row was created
    assert _count(storage, "doc_weights") == 1


@pytest.mark.parametrize(
    "hint, default, named",
    [
        (-0.1, None, "reliability_hint"),
        (1.1, 0.5, "reliability_hint"),
        (float("nan"), None, "reliability_hint"),
        (None, 50, "default_reliability"),
    ],
)
def test_a_reliability_outside_the_range_writes_nothing(storage, hint, default, named):
    # Given a payload that fits its record type
    payload = {"summary": "a sound fact"}

    # When it is written with a hint or a default that is out of range
    with pytest.raises(ValueError, match=f"{named} has to be a number from 0.0 to 1.0"):
        write_record(
            storage,
            "fact",
            payload,
            "uri://fact",
            "default",
            spec=_embed_spec(default_reliability=default),
            reliability_hint=hint,
        )

    # Then nothing was written
    assert _count(storage, "documents") == 0


@pytest.mark.parametrize("hint", [0, 1])
def test_the_ends_of_the_reliability_range_are_accepted(storage, hint):
    # Given a payload that fits its record type
    # When it is written with the lowest or the highest hint
    doc_id = write_record(
        storage,
        "fact",
        {"summary": "a sound fact"},
        "uri://fact",
        "default",
        spec=_embed_spec(),
        reliability_hint=hint,
    )

    # Then the hint is its starting score
    assert _usage_score(storage, doc_id) == hint


# AC-002: Invalid payload writes nothing
def test_ac002_invalid_payload_writes_nothing(storage):
    # Given a record type whose schema requires field `name`
    spec = _embed_spec(
        schema={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
        embed_source=None,
    )

    # When write_record is called with a payload missing `name`
    with pytest.raises(RecordValidationError) as exc:
        write_record(storage, "fact", {"other": 1}, "uri://bad", "default", spec=spec)

    # Then the error lists `name`
    assert any("name" in e for e in exc.value.errors)

    # And nothing was written to documents, vec_documents, or doc_weights
    assert _count(storage, "documents") == 0
    assert _count(storage, "vec_documents") == 0
    assert _count(storage, "doc_weights") == 0


# AC-003: No embed_source => metadata-only, no vector
def test_ac003_no_embed_source_metadata_only_no_vector(storage):
    # Given a record type with a valid schema and embed_source = None
    spec = _embed_spec(
        schema={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
        embed_source=None,
    )
    payload = {"name": "metadata-only-record"}

    # When write_record writes a valid payload
    doc_id = write_record(
        storage, "fact", payload, "uri://meta-1", "default", spec=spec
    )

    # Then a documents row and metadata are stored
    assert _metadata(storage, doc_id) == payload

    # And no vec_documents row is created
    assert _count(storage, "vec_documents") == 0

    # And the record is retrievable via metadata search (json_extract)
    row = storage._conn.execute(
        "SELECT id FROM documents WHERE json_extract(metadata, '$.name') = ?",
        ("metadata-only-record",),
    ).fetchone()
    assert row is not None and row[0] == doc_id


# AC-004: reliability_hint wins the ladder
def test_ac004_reliability_hint_wins(storage):
    # Given a record type with default_reliability = 0.5
    spec = _embed_spec(default_reliability=0.5)

    # When write_record writes with reliability_hint = 0.8
    doc_id = write_record(
        storage,
        "fact",
        {"summary": "hint wins"},
        "uri://r1",
        "default",
        spec=spec,
        reliability_hint=0.8,
    )

    # Then usage_score is seeded to 0.8
    assert _usage_score(storage, doc_id) == pytest.approx(0.8)


# AC-005: default_reliability used when no hint
def test_ac005_default_reliability_used_when_no_hint(storage):
    # Given a record type with default_reliability = 0.5
    spec = _embed_spec(default_reliability=0.5)

    # When write_record writes with reliability_hint = None
    doc_id = write_record(
        storage, "fact", {"summary": "use default"}, "uri://r2", "default", spec=spec
    )

    # Then usage_score is seeded to 0.5
    assert _usage_score(storage, doc_id) == pytest.approx(0.5)


# AC-006: Platform default 0.0 when neither given
def test_ac006_platform_default_zero(storage):
    # Given a record type with default_reliability = None
    spec = _embed_spec(default_reliability=None)

    # When write_record writes with reliability_hint = None
    doc_id = write_record(
        storage, "fact", {"summary": "no seeds"}, "uri://r3", "default", spec=spec
    )

    # Then usage_score is seeded to 0.0
    assert _usage_score(storage, doc_id) == pytest.approx(0.0)


# AC-007: First write inserts
def test_ac007_first_write_inserts(storage):
    # Given no existing document for (uri, plugin, record_type)
    spec = _embed_spec()
    assert _count(storage, "documents") == 0

    # When write_record writes a valid payload
    doc_id = write_record(
        storage, "fact", {"summary": "first"}, "uri://ins-1", "default", spec=spec
    )

    # Then a new document is inserted with a fresh doc_id
    assert isinstance(doc_id, int)
    assert _count(storage, "documents") == 1
    existing = storage.lookup_existing_docs("uri://ins-1", "test_plugin", "fact")
    assert len(existing) == 1 and existing[0]["id"] == doc_id


# AC-008: Re-write with changed payload updates in place
def test_ac008_rewrite_updates_in_place(storage):
    # Given an existing document for the same uri and record_type
    spec = _embed_spec()
    first_id = write_record(
        storage,
        "fact",
        {"summary": "version one"},
        "uri://upd-1",
        "default",
        spec=spec,
        reliability_hint=0.7,
    )
    # Apply a feedback signal so we can prove the weight row survives the update
    storage.update_weight(first_id, signal=3)
    signal_count_before = storage._conn.execute(
        "SELECT signal_count FROM doc_weights WHERE doc_id = ?", (first_id,)
    ).fetchone()[0]

    # When write_record writes a payload with a different content hash
    ctx = IngestionContext(
        uri="uri://upd-1", is_update=True, previous_doc_ids=[first_id]
    )
    second_id = write_record(
        storage,
        "fact",
        {"summary": "version two — changed"},
        "uri://upd-1",
        "default",
        spec=spec,
        context=ctx,
    )

    # Then the existing document is updated in place (same doc_id, no duplicate)
    assert second_id == first_id
    assert _count(storage, "documents") == 1
    assert _metadata(storage, first_id) == {"summary": "version two — changed"}

    # And its doc_id and weight row are preserved (not duplicated / not reset)
    assert _count(storage, "doc_weights") == 1
    signal_count_after = storage._conn.execute(
        "SELECT signal_count FROM doc_weights WHERE doc_id = ?", (first_id,)
    ).fetchone()[0]
    assert signal_count_after == signal_count_before

    # And the vector was replaced: the record is now nearest to its new text
    assert _embedding(storage, first_id) == _packed("version two — changed")


# AC-009: Payload key `uri` stays namespaced under metadata
def test_ac009_payload_uri_key_stays_namespaced(storage):
    # Given a schema that permits a payload property literally named `uri`
    spec = _embed_spec(
        schema={
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "uri": {"type": "string"},
            },
            "required": ["summary"],
        },
    )
    payload = {"summary": "has a uri key", "uri": "x"}

    # When write_record writes a payload containing uri = "x"
    doc_id = write_record(
        storage, "fact", payload, "uri://envelope", "default", spec=spec
    )

    # Then the value is stored at metadata.uri
    meta_uri = storage._conn.execute(
        "SELECT json_extract(metadata, '$.uri') FROM documents WHERE id = ?",
        (doc_id,),
    ).fetchone()[0]
    assert meta_uri == "x"

    # And it does not collide with the envelope uri column
    envelope_uri = storage._conn.execute(
        "SELECT uri FROM documents WHERE id = ?", (doc_id,)
    ).fetchone()[0]
    assert envelope_uri == "uri://envelope"


# ---------------------------------------------------------------------------
# Identity is (uri, plugin, record_type), whatever the context holds
# ---------------------------------------------------------------------------


def _typed_spec(name: str) -> RecordTypeSpec:
    return RecordTypeSpec(
        name=name,
        description=f"A {name}.",
        schema={
            "type": "object",
            "properties": {name: {"type": "string"}},
            "required": [name],
        },
        plugin="test_plugin",
    )


def test_context_never_redirects_a_write_to_another_record_type(storage):
    # Given a plugin that wrote two record types for one uri
    uri = "uri://meeting"
    metrics, strawman = _typed_spec("metrics"), _typed_spec("strawman")
    metrics_id = write_record(
        storage, "metrics", {"metrics": "v1"}, uri, "default", spec=metrics
    )
    strawman_id = write_record(
        storage, "strawman", {"strawman": "v1"}, uri, "default", spec=strawman
    )

    # When both are rewritten with the pipeline's per-uri context, which lists
    # the rows of both types
    ctx = IngestionContext(
        uri=uri, is_update=True, previous_doc_ids=[metrics_id, strawman_id]
    )
    for record_type, spec in (("metrics", metrics), ("strawman", strawman)):
        write_record(
            storage,
            record_type,
            {record_type: "v2"},
            uri,
            "default",
            spec=spec,
            context=ctx,
        )

    # Then each record type updated its own row
    assert _metadata(storage, metrics_id) == {"metrics": "v2"}
    assert _metadata(storage, strawman_id) == {"strawman": "v2"}
    assert _count(storage, "documents") == 2


def test_parent_uri_context_does_not_collapse_segments(storage):
    # Given a document row and the context the pipeline built for its uri
    spec = _embed_spec()
    parent_id = write_record(
        storage, "fact", {"summary": "whole"}, "uri://doc", "default", spec=spec
    )
    ctx = IngestionContext(
        uri="uri://doc", is_update=True, previous_doc_ids=[parent_id]
    )

    # When segments with their own uris are written with that context
    segment_ids = [
        write_record(
            storage,
            "fact",
            {"summary": f"part {i}"},
            f"uri://doc#chunk-{i}",
            "default",
            spec=spec,
            context=ctx,
        )
        for i in range(2)
    ]

    # Then each segment has its own row and the document is untouched
    assert len({parent_id, *segment_ids}) == 3
    assert _metadata(storage, parent_id) == {"summary": "whole"}


# ---------------------------------------------------------------------------
# What the record type declares, and what the caller passes, reaches the row
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("embed_source", [["summary"], None])
def test_declared_decay_is_copied_to_the_weight_row(storage, embed_source):
    # Given a record type that declares a 30-day half-life
    spec = _embed_spec(embed_source=embed_source)
    spec.decay_half_life_days = 30.0

    # When a record of that type is written
    doc_id = write_record(
        storage, "fact", {"summary": "fades"}, "uri://decay", "default", spec=spec
    )

    # Then its weight row carries the half-life
    row = storage._conn.execute(
        "SELECT decay_half_life_days FROM doc_weights WHERE doc_id = ?", (doc_id,)
    ).fetchone()
    assert row[0] == pytest.approx(30.0)


@pytest.mark.parametrize("embed_source", [["summary"], None])
@pytest.mark.parametrize(("before", "after"), [(30.0, 7.0), (None, 7.0), (30.0, None)])
def test_an_update_takes_the_declared_decay_and_keeps_the_rest(
    storage, embed_source, before, after
):
    # Given a rated record whose type has changed its half-life since
    spec = _embed_spec(embed_source=embed_source)
    spec.decay_half_life_days = before
    write = {"uri": "uri://decay", "tenant_id": "default", "spec": spec}
    doc_id = write_record(storage, "fact", {"summary": "v1"}, **write)
    storage.update_weight(doc_id, 4, tombstone=True)
    with storage.transaction():
        storage._conn.execute(
            "UPDATE doc_weights SET created_at = '2020-01-01' WHERE doc_id = ?",
            (doc_id,),
        )
    earned = _weight(storage, doc_id)
    spec.decay_half_life_days = after

    # When the record is written again
    write_record(storage, "fact", {"summary": "v2"}, **write)

    # Then it has the new half-life, and its score, age and tombstone are kept
    assert earned["decay_half_life_days"] == before
    assert _weight(storage, doc_id) == earned | {"decay_half_life_days": after}


def test_a_failed_decay_update_undoes_the_whole_update(storage, monkeypatch):
    # Given a stored record, and a weight row that can't be written
    write = {"uri": "uri://decay", "tenant_id": "default", "spec": _embed_spec()}
    doc_id = write_record(storage, "fact", {"summary": "v1"}, **write)

    def fail(*_: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(storage, "set_decay_half_life", fail)

    # When the record is written again
    with pytest.raises(RuntimeError, match="disk full"):
        write_record(storage, "fact", {"summary": "v2"}, **write)

    # Then it is as it was
    assert _metadata(storage, doc_id) == {"summary": "v1"}


def _weight(adapter: StorageAdapter, doc_id: int) -> dict:
    cursor = adapter._conn.execute(
        "SELECT * FROM doc_weights WHERE doc_id = ?", (doc_id,)
    )
    return dict(zip([column[0] for column in cursor.description], cursor.fetchone()))


def _envelope(adapter: StorageAdapter, doc_id: int) -> tuple:
    return adapter._conn.execute(
        "SELECT plugin_version, semantic_type, media_type FROM documents WHERE id = ?",
        (doc_id,),
    ).fetchone()


@pytest.mark.parametrize("embed_source", [["summary"], None])
def test_update_refreshes_the_envelope_fields_it_is_given(storage, embed_source):
    # Given a record written by plugin version 1.0.0
    spec = _embed_spec(embed_source=embed_source)
    doc_id = write_record(
        storage,
        "fact",
        {"summary": "old"},
        "uri://env",
        "default",
        spec=spec,
        plugin_version="1.0.0",
        semantic_type="meeting",
        media_type="text/plain",
    )

    # When version 2.0.0 rewrites it, naming only the version and media type
    write_record(
        storage,
        "fact",
        {"summary": "new"},
        "uri://env",
        "default",
        spec=spec,
        plugin_version="2.0.0",
        media_type="text/markdown",
    )

    # Then the row carries both, and keeps the semantic type it already had
    assert _envelope(storage, doc_id) == ("2.0.0", "meeting", "text/markdown")


def test_envelope_defaults_on_insert(storage):
    # Given / When a record is written without envelope fields
    doc_id = write_record(
        storage, "fact", {"summary": "x"}, "uri://d", "default", spec=_embed_spec()
    )

    # Then they are stored as the documented defaults
    assert _envelope(storage, doc_id) == ("0.0.0", "", "")


# ---------------------------------------------------------------------------
# Changing a record type's embed_source
# ---------------------------------------------------------------------------


def test_rewrite_after_embed_source_is_added_creates_the_vector(storage):
    # Given a record written while its type was metadata-only
    payload = {"summary": "payments service"}
    doc_id = write_record(
        storage,
        "fact",
        payload,
        "uri://e",
        "default",
        spec=_embed_spec(embed_source=None),
    )
    assert _embedding(storage, doc_id) is None

    # When the type gains an embed_source and the record is written again
    write_record(storage, "fact", payload, "uri://e", "default", spec=_embed_spec())

    # Then the record is vector-searchable
    assert _embedding(storage, doc_id) == _packed("payments service")


def test_rewrite_after_embed_source_is_removed_drops_the_vector(storage):
    # Given a record written with a vector
    doc_id = write_record(
        storage, "fact", {"summary": "old"}, "uri://e", "default", spec=_embed_spec()
    )
    assert _embedding(storage, doc_id) is not None

    # When its type no longer embeds and the record is written again
    write_record(
        storage,
        "fact",
        {"summary": "new"},
        "uri://e",
        "default",
        spec=_embed_spec(embed_source=None),
    )

    # Then no vector of the outdated text stays searchable
    assert _embedding(storage, doc_id) is None


def test_rewrite_moves_a_segment_to_the_parent_it_is_given(storage):
    # Given a segment written under one parent
    old_parent, new_parent = (
        storage.save_parent(
            uri=f"uri://{name}", plugin="test_plugin", record_type="src", metadata={}
        )
        for name in ("old", "new")
    )
    write = {"uri": "uri://seg", "tenant_id": "default", "spec": _embed_spec()}
    doc_id = write_record(
        storage, "fact", {"summary": "a"}, parent_id=old_parent, **write
    )

    # When it is written again under another parent, then without one
    write_record(storage, "fact", {"summary": "b"}, parent_id=new_parent, **write)
    write_record(storage, "fact", {"summary": "c"}, **write)

    # Then the new parent is stored, and omitting it leaves it as it is
    row = storage._conn.execute(
        "SELECT parent_id FROM documents WHERE id = ?", (doc_id,)
    ).fetchone()
    assert row == (new_parent,)


@pytest.mark.parametrize("embed_source", [["summary"], None])
def test_rewrite_rejects_an_impossible_parent(storage, embed_source):
    # Given a stored record
    spec = _embed_spec(embed_source=embed_source)
    doc_id = write_record(
        storage, "fact", {"summary": "a"}, "uri://x", "default", spec=spec
    )

    # When it is rewritten under a parent that does not exist, or under itself
    for parent_id in (doc_id + 100, doc_id):
        with pytest.raises(ValueError, match=f"id={parent_id}"):
            write_record(
                storage,
                "fact",
                {"summary": "b"},
                "uri://x",
                "default",
                spec=spec,
                parent_id=parent_id,
            )

    # Then nothing changed
    assert _metadata(storage, doc_id) == {"summary": "a"}


def test_update_metadata_keeps_the_vector_by_default(storage):
    # Given a record with a vector
    doc_id = write_record(
        storage, "fact", {"summary": "a"}, "uri://x", "default", spec=_embed_spec()
    )

    # When a caller only updates its metadata
    storage.update_metadata(doc_id, {"summary": "a", "note": "b"})

    # Then the vector is still there
    assert _embedding(storage, doc_id) == _packed("a")


def test_a_vector_made_beforehand_is_stored_as_it_is(storage, monkeypatch):
    # Given a plugin that already made the vector, and a model that is gone
    vector = embed_text("Made in a batch.")
    monkeypatch.setenv("TEAM_MIND_MODEL_DIR", "/nowhere")

    # When it writes the record with that vector
    doc_id = write_record(
        storage,
        "fact",
        {"summary": "Made in a batch."},
        "x://1",
        "default",
        spec=_embed_spec(),
        vector=vector,
    )

    # Then the vector is stored, and nothing was embedded again
    assert _embedding(storage, doc_id) == struct.pack("768f", *vector)
