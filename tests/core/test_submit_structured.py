"""
SPEC-012 / STORY-003: submit_structured endpoint and ingest_structured pipeline

Each record of a batch is checked strictly, and one that fails does not hold up the
others (ADR-011, section 5).
"""

import asyncio
import time
from typing import Any, TypeAlias

import pytest
from looking_inside import read_record, read_records
from stand_ins import StandInObserver, StandInToolProvider, open_record_type
from tool_calls import ask, ask_for_text

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.ingestion import IngestionPipeline, RefusedRecord, WrittenRecord
from team_mind_mcp.ingestion_plugin import IngestionPlugin
from team_mind_mcp.plugins import EventFilter, IngestionEvent, RecordTypeSpec
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.storage import RecordDraft, SavedRecord, Storage, StorageError
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore


@pytest.fixture
def registry(registry: PluginRegistry) -> PluginRegistry:
    """Has the plugin ``catalog``, which takes profiles of services."""
    profile = RecordTypeSpec(
        name="service_profile",
        description="What a service does.",
        schema={
            "type": "object",
            "properties": {"name": {"type": "string"}, "summary": {"type": "string"}},
            "required": ["name", "summary"],
        },
        submittable=True,
        embed_source=["summary"],
    )
    registry.register(StandInToolProvider("catalog", record_types=[profile]))
    return registry


@pytest.fixture
def ingestion(registry: PluginRegistry, storage: Storage) -> IngestionPlugin:
    """The plugin with the tool ``submit_structured``."""
    return IngestionPlugin(registry, storage=storage)


def profile_of(service: str, summary: str = "Takes payments.") -> dict[str, Any]:
    """A valid record, as a caller submits it."""
    return {
        "record_type": "service_profile",
        "uri": f"service://{service}",
        "payload": {"name": service, "summary": summary},
    }


def stored_uris(records: SqliteRecordStore) -> list[str]:
    return [record.uri for record in read_records(records)]


# The answer for each record of a batch.
Results: TypeAlias = list[WrittenRecord | RefusedRecord]


def statuses(results: Results) -> list[str]:
    return [result["status"] for result in results]


def written_id(result: WrittenRecord | RefusedRecord) -> int:
    """The id of a submitted record, which has to be written."""
    assert result["status"] == "written"
    return result["doc_id"]


def errors_of(result: WrittenRecord | RefusedRecord) -> list[str]:
    """What is wrong with a submitted record, which has to be refused."""
    assert result["status"] == "error"
    return result["errors"]


# --- Writing records ---


@pytest.mark.parametrize(
    "services",
    [
        pytest.param(["a", "b"], id="AC-001 a batch"),
        pytest.param(["a"], id="AC-005 a single record"),
    ],
)
async def test_valid_records_are_written(
    ingestion: IngestionPlugin, records: SqliteRecordStore, services: list[str]
) -> None:
    """
    AC-001: Batch of valid records is written
    AC-005: Single-record list behaves as one write
    """
    # Given valid profiles
    profiles = [profile_of(service) for service in services]

    # When they are submitted
    results = await ask(ingestion, "submit_structured", records=profiles)

    # Then each is written as it is
    stored = read_records(records)
    assert [(record.uri, record.metadata) for record in stored] == [
        (record["uri"], record["payload"]) for record in profiles
    ]

    # And the answer has the id of each, in order
    assert results == [
        {
            "uri": record.uri,
            "record_type": "service_profile",
            "status": "written",
            "doc_id": record.id,
        }
        for record in stored
    ]


async def test_submitting_a_uri_again_updates_its_record(
    pipeline: IngestionPipeline, records: SqliteRecordStore
) -> None:
    """AC-006: Re-submitting same uri updates, not duplicates"""
    # Given a record that was submitted
    [first] = await pipeline.ingest_structured([profile_of("a", "Version one.")])

    # When the same URI is submitted with another payload
    changed = profile_of("a", "Version two.")
    [second] = await pipeline.ingest_structured([changed])

    # Then that record is updated, and there is no other
    assert written_id(second) == written_id(first)
    assert stored_uris(records) == ["service://a"]
    assert read_record(records, written_id(first)).metadata == changed["payload"]


async def test_a_newer_record_is_not_replaced_by_one_that_took_longer(
    pipeline: IngestionPipeline,
    records: SqliteRecordStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an older version whose text takes longer to embed than the newer one's
    def embed(text: str) -> list[float]:
        time.sleep(0.1 if text == "Older." else 0)
        return embed_text(text)

    monkeypatch.setattr("team_mind_mcp.ingestion.embed_text", embed)

    # When both are submitted right after each other
    await asyncio.gather(
        pipeline.ingest_structured([profile_of("a", "Older.")]),
        pipeline.ingest_structured([profile_of("a", "Newer.")]),
    )

    # Then the newer one is what stays
    [stored] = read_records(records)
    assert stored.metadata["summary"] == "Newer."


async def test_a_submitted_record_can_be_read_back(
    ingestion: IngestionPlugin, registry: PluginRegistry, storage: Storage
) -> None:
    # Given a submitted record, whose URI names nothing that can be fetched
    record = profile_of("a")
    await ask(ingestion, "submit_structured", records=[record])

    # When its full document is requested, then its payload comes back
    retrieval = DocumentRetrievalPlugin(storage, registry)
    document = await ask(retrieval, "get_full_document", uri=record["uri"])
    assert document["parent"]["metadata"] == record["payload"]
    assert document["segments"] == []


# --- Refusing records ---


async def test_an_empty_batch_is_refused(
    ingestion: IngestionPlugin, records: SqliteRecordStore
) -> None:
    """AC-007: Empty batch is rejected"""
    # When a batch without records is submitted
    answer = await ask_for_text(ingestion, "submit_structured", records=[])

    # Then the answer says what is missing, and nothing is written
    assert "requires at least one record" in answer
    assert read_records(records) == []


async def test_an_invalid_record_does_not_hold_up_the_others(
    pipeline: IngestionPipeline, records: SqliteRecordStore
) -> None:
    """AC-002: One invalid record does not sink the batch"""
    # Given three records, the second without a summary
    profiles = [profile_of(service) for service in ("a", "b", "c")]
    del profiles[1]["payload"]["summary"]

    # When they are submitted
    results = await pipeline.ingest_structured(profiles)

    # Then the first and third are written, and the second is not
    assert statuses(results) == ["written", "error", "written"]
    assert stored_uris(records) == ["service://a", "service://c"]

    # And the answer says what is wrong with it
    assert errors_of(results[1]) == ["'summary' is a required property"]


@pytest.mark.parametrize("record_type", ["nobodys_type", "internal_type"])
async def test_a_type_that_is_not_submittable_is_refused(
    pipeline: IngestionPipeline,
    registry: PluginRegistry,
    records: SqliteRecordStore,
    record_type: str,
) -> None:
    """AC-004: Non-submittable record_type is rejected"""
    # Given a record type that a plugin keeps to itself
    internal = open_record_type("internal_type", submittable=False)
    registry.register(StandInToolProvider(record_types=[internal]))

    # When a record of that type, or of one that nobody declares, is submitted
    record = profile_of("a") | {"record_type": record_type}
    [result] = await pipeline.ingest_structured([record])

    # Then it is refused and nothing is written
    assert errors_of(result) == [f"Record type '{record_type}' is not submittable."]
    assert read_records(records) == []


def without(field: str) -> dict[str, Any]:
    """A record that lacks one of its fields."""
    record = profile_of("x")
    del record[field]
    return record


@pytest.mark.parametrize(
    ("malformed", "complaint"),
    [
        pytest.param("not an object", "is not of type 'object'", id="text"),
        pytest.param(without("uri"), "'uri' is a required", id="no uri"),
        pytest.param(
            profile_of("x") | {"uri": ""}, "non-empty 'uri'", id="an empty uri"
        ),
        pytest.param(
            without("record_type"), "'record_type' is a required", id="no record_type"
        ),
        pytest.param(
            profile_of("x") | {"record_type": ["a"]},
            "record_type: ['a'] is not of type 'string'",
            id="a list of record types",
        ),
        pytest.param(without("payload"), "'payload' is a required", id="no payload"),
        pytest.param(
            profile_of("x") | {"payload": "{}"},
            "payload: '{}' is not of type 'object'",
            id="payload is text",
        ),
        pytest.param(
            profile_of("x") | {"tenant_id": "acme"},
            "'tenant_id' was unexpected",
            id="an option that a record does not have",
        ),
        pytest.param(
            profile_of("x") | {"reliability_hint": "high"},
            "reliability_hint: 'high' is not of type 'number'",
            id="reliability_hint is text",
        ),
        pytest.param(
            profile_of("x") | {"reliability_hint": None},
            "reliability_hint: None is not of type 'number'",
            id="reliability_hint is null",
        ),
        pytest.param(
            profile_of("x") | {"reliability_hint": True},
            "reliability_hint: True is not of type 'number'",
            id="reliability_hint is a boolean",
        ),
        pytest.param(
            profile_of("x") | {"reliability_hint": 1.5},
            "reliability_hint: 1.5 is greater than the maximum of 1.0",
            id="reliability_hint is out of range",
        ),
        pytest.param(
            profile_of("x")
            | {"payload": {"name": "", "summary": "", "_sent_text": ""}},
            "_sent_text: this name is reserved for Team Mind.",
            id="the key that the pipeline keeps sent text under",
        ),
    ],
)
async def test_a_malformed_record_is_reported_beside_its_valid_sibling(
    pipeline: IngestionPipeline,
    records: SqliteRecordStore,
    malformed: Any,
    complaint: str,
) -> None:
    # Given a malformed record next to a valid one
    # When both are submitted
    results = await pipeline.ingest_structured([malformed, profile_of("ok")])

    # Then the malformed one is refused for what is wrong with it
    assert statuses(results) == ["error", "written"]
    [error] = errors_of(results[0])
    assert complaint in error

    # And only the valid one is written
    assert stored_uris(records) == ["service://ok"]


async def test_a_schema_that_cannot_be_followed_does_not_sink_the_batch(
    pipeline: IngestionPipeline, registry: PluginRegistry, records: SqliteRecordStore
) -> None:
    # Given a record type whose schema names a part that doesn't exist
    broken = RecordTypeSpec(
        name="note",
        description="A note.",
        schema={
            "type": "object",
            "properties": {"text": {"$ref": "#/$defs/missing"}},
        },
        submittable=True,
    )
    registry.register(StandInToolProvider("broken", record_types=[broken]))

    # When such a record is submitted beside a good one
    note = {"uri": "note://1", "record_type": "note", "payload": {"text": "Hi."}}
    results = await pipeline.ingest_structured([profile_of("a"), note])

    # Then only that one is an error
    assert statuses(results) == ["written", "error"]
    assert "missing" in errors_of(results[1])[0]
    assert stored_uris(records) == ["service://a"]


# --- Telling the observers ---


async def test_observers_hear_of_the_record_types_they_filter_for(
    pipeline: IngestionPipeline, registry: PluginRegistry
) -> None:
    """AC-003: Observers fire on submitted record_type"""
    # Given an observer of service profiles, and one of another record type
    matching = StandInObserver(
        "matching", event_filter=EventFilter(record_types=["service_profile"])
    )
    other = StandInObserver("other", event_filter=EventFilter(record_types=["note"]))
    registry.register(matching)
    registry.register(other)

    # When a service profile is submitted
    [result] = await pipeline.ingest_structured([profile_of("a")])

    # Then the first hears of it, and the other is not called
    written = IngestionEvent(
        plugin="catalog",
        record_type="service_profile",
        uris=["service://a"],
        doc_ids=[written_id(result)],
    )
    assert matching.calls == [[written]]
    assert other.calls == []


async def test_a_failure_to_store_one_record_does_not_sink_the_batch(
    pipeline: IngestionPipeline,
    registry: PluginRegistry,
    records: SqliteRecordStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an observer, and a store that fails at the second of three profiles
    observer = StandInObserver()
    registry.register(observer)
    save = SqliteRecordStore.save

    async def fail_on_b(records: SqliteRecordStore, record: RecordDraft) -> SavedRecord:
        if record.key.uri == "service://b":
            raise StorageError("database is locked") from TimeoutError()
        return await save(records, record)

    monkeypatch.setattr(SqliteRecordStore, "save", fail_on_b)

    # When they are submitted
    profiles = [profile_of(service) for service in ("a", "b", "c")]
    results = await pipeline.ingest_structured(profiles)

    # Then only the second is an error, and it says why, in the database's own words
    assert statuses(results) == ["written", "error", "written"]
    assert errors_of(results[1]) == ["Not written: TimeoutError: database is locked"]
    assert stored_uris(records) == ["service://a", "service://c"]

    # And the observer hears of the two that were written
    [events] = observer.calls
    assert [event.uris for event in events] == [["service://a"], ["service://c"]]


class FailingObserver(StandInObserver):
    """Hears events, and then fails."""

    def __init__(self, error: BaseException) -> None:
        super().__init__("failing_observer")
        self._error = error

    async def on_ingest_complete(self, events: list[IngestionEvent]) -> None:
        await super().on_ingest_complete(events)
        raise self._error


async def test_an_observer_that_fails_does_not_hide_what_was_written(
    ingestion: IngestionPlugin,
    registry: PluginRegistry,
    records: SqliteRecordStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Given one observer that fails and one that works
    healthy = StandInObserver("healthy")
    registry.register(FailingObserver(RuntimeError("audit log unreachable")))
    registry.register(healthy)

    # When a record is submitted
    [result] = await ask(ingestion, "submit_structured", records=[profile_of("a")])

    # Then the caller still learns that it is written, and its id
    [stored] = read_records(records)
    assert (result["status"], result["doc_id"]) == ("written", stored.id)

    # And the other observer hears of it, and the log names the one that failed
    assert len(healthy.calls) == 1
    assert "Observer 'failing_observer' failed" in caplog.text


class ForgetfulObserver(StandInObserver):
    """Empties the events that it hears."""

    async def on_ingest_complete(self, events: list[IngestionEvent]) -> None:
        for event in events:
            event.doc_ids.clear()


async def test_an_observer_that_changes_its_events_leaves_the_answer_alone(
    ingestion: IngestionPlugin, registry: PluginRegistry, records: SqliteRecordStore
) -> None:
    # Given an observer that takes the ids out of the events
    registry.register(ForgetfulObserver())

    # When a record is submitted
    [result] = await ask(ingestion, "submit_structured", records=[profile_of("a")])

    # Then the answer still has the record's id
    [stored] = read_records(records)
    assert written_id(result) == stored.id


async def test_an_observer_that_is_cancelled_cancels_the_call(
    pipeline: IngestionPipeline, registry: PluginRegistry
) -> None:
    # Given an observer that is cancelled
    registry.register(FailingObserver(asyncio.CancelledError()))

    # When a record is submitted, then the call is cancelled too
    with pytest.raises(asyncio.CancelledError):
        await pipeline.ingest_structured([profile_of("a")])
