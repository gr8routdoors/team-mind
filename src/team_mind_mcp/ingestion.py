"""Taking in files and records: finding them, handing them out, telling observers."""

import asyncio
import logging
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, Literal, TypedDict

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.file_uris import canonical_uri, source_uri
from team_mind_mcp.json_types import JsonObject, JsonSchema, is_json_object
from team_mind_mcp.media_types import filter_uris_by_media_type, get_media_type
from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionContext,
    IngestionEvent,
    IngestObserver,
    IngestProcessor,
    RecordTypeSpec,
)
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.reliability import reliability_schema
from team_mind_mcp.sent_texts import Ingest, ingesting
from team_mind_mcp.sources import find_sources
from team_mind_mcp.storage import SENT_TEXT, StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.toolkit import (
    text_to_embed,
    validate_record,
    write_record,
)

logger = logging.getLogger(__name__)

# What a caller sends for each record that it submits.
RECORD_SCHEMA: JsonSchema = {
    "type": "object",
    "properties": {
        "record_type": {
            "type": "string",
            "description": "The refined record type (routing key).",
        },
        "payload": {
            "type": "object",
            "description": (
                "The record as JSON; validated against the record type's schema. "
                "Stored 1:1 as the metadata sub-document."
            ),
        },
        "uri": {
            "type": "string",
            "description": "Identity key for idempotency / updates.",
        },
        "reliability_hint": reliability_schema(
            "Optional confidence seed (0.0–1.0); top rung of SPEC-007 reliability "
            "seeding."
        ),
    },
    "required": ["record_type", "payload", "uri"],
    "additionalProperties": False,
}


class WrittenRecord(TypedDict):
    """The answer for a submitted record that was stored."""

    uri: str
    record_type: str
    status: Literal["written"]
    doc_id: int


class RefusedRecord(TypedDict):
    """The answer for a submitted record that wasn't stored.

    The URI and the record type are as they were sent in, whatever that was.
    """

    uri: Any
    record_type: Any
    status: Literal["error"]
    errors: list[str]


def _answer(
    record: Any, outcome: IngestionEvent | list[str]
) -> WrittenRecord | RefusedRecord:
    """Tell the caller what became of a submitted record."""
    if isinstance(outcome, IngestionEvent):
        return {
            "uri": record["uri"],
            "record_type": record["record_type"],
            "status": "written",
            "doc_id": outcome.doc_ids[0],
        }
    # Records are external JSON, so even the shape is not guaranteed.
    fields: JsonObject = record if is_json_object(record) else {}
    return {
        "uri": fields.get("uri"),
        "record_type": fields.get("record_type"),
        "status": "error",
        "errors": outcome,
    }


def _errors_in_payload(payload: JsonObject, schema: JsonSchema) -> list[str]:
    errors = validate_record(payload, schema)
    if not errors and SENT_TEXT in payload:
        errors = [f"{SENT_TEXT}: this name is reserved for Team Mind."]
    return errors


def _look_up_context(
    storage: StorageAdapter | None,
    uri: str,
    plugin: str,
    plugin_version: str,
    record_types: list[str],
) -> IngestionContext:
    """Tell what a plugin has stored for a URI before."""
    if storage is None:
        return IngestionContext(uri=uri)
    existing = [
        document
        for record_type in record_types
        for document in storage.lookup_existing_docs(uri, plugin, record_type)
    ]
    if not existing:
        return IngestionContext(uri=uri)
    previous_version = existing[-1].get("plugin_version")
    return IngestionContext(
        uri=uri,
        is_update=True,
        plugin_version_changed=previous_version not in (None, plugin_version),
        previous_doc_ids=[document["id"] for document in existing],
        previous_content_hash=existing[-1].get("content_hash"),
        previous_plugin_version=previous_version,
    )


def _share_of(
    bundle: IngestionBundle, processor: IngestProcessor, uris: list[str]
) -> IngestionBundle:
    """The part of a bundle that one processor works on, and sees."""
    record_types = [spec.name for spec in processor.record_types]
    return IngestionBundle(
        uris=uris,
        contexts={
            uri: _look_up_context(
                bundle.storage, uri, processor.name, processor.version, record_types
            )
            for uri in uris
        },
        semantic_types=bundle.semantic_types,
        reliability_hint=bundle.reliability_hint,
        tenant_id=bundle.tenant_id,
        storage=bundle.storage,
        contents=_only(uris, bundle.contents),
        declared_media_types=_only(uris, bundle.declared_media_types),
    )


def _only(uris: list[str], by_uri: dict[str, str]) -> dict[str, str]:
    return {uri: by_uri[uri] for uri in uris if uri in by_uri}


def _log_unless_stopped(message: str, error: BaseException) -> None:
    """Log what a plugin raised, so that the other plugins' work still counts.

    Raises:
        BaseException: It is no error, but the ingest itself being stopped.
    """
    if not isinstance(error, Exception):
        raise error
    logger.error(message, exc_info=error)


class IngestionPipeline:
    """Two-phase ingestion pipeline with context-aware processing."""

    def __init__(
        self,
        registry: PluginRegistry,
        storage: StorageAdapter | None = None,
        tenant_manager: TenantStorageManager | None = None,
    ):
        self.registry = registry
        self.storage = storage
        self.tenant_manager = tenant_manager
        self._turn_to_write = asyncio.Lock()

    @contextmanager
    def _tenant_storage(self, tenant_id: str) -> Generator[StorageAdapter | None]:
        """Lend the tenant's storage for as long as the work on it takes.

        Creates the tenant if it doesn't exist.
        """
        if self.tenant_manager is None:
            yield self.storage
            return

        try:
            self.tenant_manager.get_adapter(tenant_id)
        except ValueError:
            self.tenant_manager.create_tenant(tenant_id)
        with self.tenant_manager.keep_open(tenant_id) as adapter:
            yield adapter

    async def ingest(
        self,
        uris: list[str],
        semantic_types: list[str] | None = None,
        reliability_hint: float | None = None,
        tenant_id: str = "default",
        contents: dict[str, str] | None = None,
        declared_media_types: dict[str, str] | None = None,
    ) -> IngestionBundle | None:
        """Process URIs in two phases: processors write data, observers react.

        Args:
            uris: URIs to ingest (by-reference and/or by-value identity keys).
            semantic_types: Routing types; ``None``/``[]`` reaches wildcard
                processors only.
            reliability_hint: Optional SPEC-007 reliability seed.
            tenant_id: Target tenant (auto-created if missing).
            contents: Optional inline by-value content keyed by URI (SPEC-012
                STORY-006). URIs present here bypass resolution/fetch and their
                content is threaded to processors via the bundle.
            declared_media_types: Optional caller-declared media types keyed by
                URI, used for media-type filtering of inline items (which carry
                no file extension to infer from).

        Returns the bundle with collected events, or None if there was nothing
        to ingest. Items that could not be read are in its ``failures``.
        """
        contents = {canonical_uri(uri): text for uri, text in (contents or {}).items()}

        def address_of(uri: str) -> str:
            """Return the address that an item is stored under."""
            address = canonical_uri(uri)
            return address if address in contents else source_uri(uri)

        found, failures = find_sources(
            [address_of(uri) for uri in uris], inline_uris=contents.keys()
        )
        if not found:
            return IngestionBundle(uris=[], failures=failures) if failures else None

        with self._tenant_storage(tenant_id) as storage:
            bundle = IngestionBundle(
                uris=found,
                semantic_types=semantic_types or [],
                reliability_hint=reliability_hint,
                tenant_id=tenant_id,
                storage=storage,
                contents=contents,
                declared_media_types={
                    address_of(uri): media_type
                    for uri, media_type in (declared_media_types or {}).items()
                },
                failures=failures,
            )
            await self._run_processors(bundle)
            await self._broadcast_events(bundle.events)
            return bundle

    def _divide(
        self, bundle: IngestionBundle
    ) -> list[tuple[IngestProcessor, IngestionBundle]]:
        """Give each processor for the bundle's semantic types a bundle of its own.

        It holds the URIs whose media type the processor supports. Without semantic
        types, only the processors for any type (``["*"]``) get one. The URIs that
        nobody gets are noted in ``unaccepted``.
        """
        shares: list[tuple[IngestProcessor, IngestionBundle]] = []
        for processor in self.registry.get_processors_for_semantic_types(
            bundle.semantic_types
        ):
            uris = filter_uris_by_media_type(
                bundle.uris,
                self.registry.get_media_types(processor),
                declared=bundle.declared_media_types,
            )
            if uris:
                shares.append((processor, _share_of(bundle, processor, uris)))

        accepted = {uri for _, share in shares for uri in share.uris}
        bundle.unaccepted = {
            uri: bundle.declared_media_types.get(uri) or get_media_type(uri)
            for uri in bundle.uris
            if uri not in accepted
        }
        return shares

    async def _run_processor(
        self, processor: IngestProcessor, bundle: IngestionBundle
    ) -> list[IngestionEvent]:
        """Let one processor store its part, and keep the text that was sent in.

        The caller may hold the only other copy of that text, so it is kept with
        whatever the processor stored, even when the processor fails halfway.
        """
        if bundle.storage is None:
            return await processor.process_bundle(bundle)
        ingest = Ingest(bundle.storage, processor.name, bundle.uris, bundle.contents)
        with ingesting(ingest):
            events = await processor.process_bundle(bundle)
        reported = {uri for event in events or [] for uri in event.uris}
        ingest.finish(reported, bundle.failures)
        return events

    async def _run_processors(self, bundle: IngestionBundle) -> None:
        """Phase 1: let the processors store the bundle, and record the outcome on it.

        A processor that raises is logged and named in ``plugin_errors``. What
        the others stored still counts, and still reaches the observers.
        """
        shares = self._divide(bundle)
        outcomes = await asyncio.gather(
            *(self._run_processor(processor, share) for processor, share in shares),
            return_exceptions=True,
        )
        uncertain: set[str] = set()
        for (processor, share), outcome in zip(shares, outcomes, strict=True):
            bundle.failures.update(share.failures)
            if isinstance(outcome, BaseException):
                _log_unless_stopped(f"Processor '{processor.name}' failed", outcome)
                bundle.plugin_errors[processor.name] = (
                    f"{type(outcome).__name__}: {outcome}"
                )
                uncertain.update(share.uris)
            else:
                bundle.events += outcome or []  # A plugin may return None for nothing.

        # One processor storing an item is enough. Otherwise one that could not
        # read it, or that raised, matters more than one that had no use for it.
        stored = {uri for event in bundle.events for uri in event.uris}
        for uri in bundle.uris:
            if uri in stored:
                bundle.stored_uris.append(uri)
                bundle.failures.pop(uri, None)
            elif uri in bundle.failures or uri in bundle.unaccepted:
                continue
            elif uri in uncertain:
                bundle.uncertain_uris.append(uri)
            else:
                bundle.unchanged_uris.append(uri)

    async def _broadcast_events(self, events: list[IngestionEvent]) -> None:
        """Phase 2: tell each observer of the events that its ``EventFilter`` lets by.

        An observer without a filter is always told. One whose filter lets nothing
        by isn't. The records are already stored when this runs, so an observer that
        raises is logged, and never turns the write into a reported failure or keeps
        the other observers from running.
        """
        notices: list[tuple[IngestObserver, list[IngestionEvent]]] = []
        for observer in self.registry.get_ingest_observers():
            event_filter = self.registry.get_event_filter(observer)
            if event_filter is None:
                notices.append((observer, events))
            elif heard := [event for event in events if event_filter.lets_by(event)]:
                notices.append((observer, heard))

        outcomes = await asyncio.gather(
            *(self._notify(observer, heard) for observer, heard in notices),
            return_exceptions=True,
        )
        for (observer, _), outcome in zip(notices, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                _log_unless_stopped(
                    f"Observer '{observer.name}' failed on completed ingestion", outcome
                )

    @staticmethod
    async def _notify(observer: IngestObserver, events: list[IngestionEvent]) -> None:
        """Tell one observer, so that even its call can only fail in its own task."""
        await observer.on_ingest_complete(events)

    async def ingest_structured(
        self,
        records: list[Any],
        tenant_id: str = "default",
    ) -> list[WrittenRecord | RefusedRecord]:
        """Validated batch push of pre-refined records (SPEC-012 STORY-003).

        Each record ``{record_type, payload, uri, reliability_hint?}`` is
        validated against its record type's JSON Schema and written through the
        canonical :func:`toolkit.write_record` — **strict per record**
        (an invalid record writes nothing and returns its errors) and
        **best-effort across the batch** (a failing record, whatever the cause,
        never rolls back or blocks a sibling). After the loop the collected
        events are broadcast to observers via the existing Phase-2 filtering, so
        observers subscribed by ``record_type`` fire.

        An empty ``records`` list is an error (parity with ``ingest_documents``).
        Returns a per-record result list: ``{"uri", "record_type", "status":
        "written", "doc_id"}`` on success, or ``{..., "status": "error",
        "errors": [...]}`` for a record that was not written.
        """
        if not records:
            raise ValueError("submit_structured requires at least one record.")

        # One batch at a time, so that an older record can't replace a newer one
        # whose text was embedded sooner.
        async with self._turn_to_write:
            with self._tenant_storage(tenant_id) as storage:
                outcomes = [
                    await self._submit(record, storage, tenant_id) for record in records
                ]

        # Observers get the events themselves, so the answers come first.
        answers = [
            _answer(record, outcome)
            for record, outcome in zip(records, outcomes, strict=True)
        ]
        await self._broadcast_events(
            [outcome for outcome in outcomes if isinstance(outcome, IngestionEvent)]
        )
        return answers

    async def _submit(
        self, record: Any, storage: StorageAdapter | None, tenant_id: str
    ) -> IngestionEvent | list[str]:
        """Write one pushed record. Return its event, or what is wrong with it.

        Never raises for a problem with one record. Each write is its own
        transaction, so a failure leaves nothing of this record behind.
        """
        errors = validate_record(record, RECORD_SCHEMA)
        if errors:
            return errors
        if not record["uri"]:
            return ["A record requires a non-empty 'uri'."]
        spec = self.registry.get_submittable_spec(record["record_type"])
        if spec is None:
            return [f"Record type '{record['record_type']}' is not submittable."]

        uri = canonical_uri(record["uri"])
        try:
            errors = _errors_in_payload(record["payload"], spec.schema)
            if errors:
                return errors
            doc_id = await self._write_submitted(record, uri, spec, storage)
        except Exception as error:
            logger.exception("Structured record '%s' could not be written", uri)
            return [f"Not written: {type(error).__name__}: {error}"]

        # A pushed record has no semantic type. Observers hear of it by its record
        # type (SPEC-012).
        return IngestionEvent(
            plugin=spec.plugin,
            record_type=spec.name,
            uris=[uri],
            doc_ids=[doc_id],
            tenant_id=tenant_id,
        )

    @staticmethod
    async def _write_submitted(
        record: JsonObject,
        uri: str,
        spec: RecordTypeSpec,
        storage: StorageAdapter | None,
    ) -> int:
        """Write a record that fits its type, and return its ``doc_id``."""
        text = text_to_embed(record["payload"], spec)
        vector = None if text is None else await asyncio.to_thread(embed_text, text)
        return write_record(
            storage,
            spec.name,
            record["payload"],
            uri,
            spec=spec,
            reliability_hint=record.get("reliability_hint"),
            vector=vector,
        )
