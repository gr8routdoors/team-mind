import asyncio
import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict
from urllib.parse import urlparse

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.file_uris import (
    canonical_uri,
    files_in,
    path_from_uri,
    source_uri,
)
from team_mind_mcp.json_types import JsonObject, JsonSchema, is_json_object
from team_mind_mcp.media_types import filter_uris_by_media_type, get_media_type
from team_mind_mcp.reliability import reliability_schema
from team_mind_mcp.sent_texts import Ingest, ingesting

if TYPE_CHECKING:
    from team_mind_mcp.server import IngestObserver, IngestProcessor, PluginRegistry
    from team_mind_mcp.storage import StorageAdapter
    from team_mind_mcp.tenant_manager import TenantStorageManager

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


@dataclass
class IngestionEvent:
    """Structured event describing what an IngestProcessor wrote during ingestion."""

    plugin: str
    record_type: str
    uris: list[str] = field(default_factory=list[str])
    doc_ids: list[int] = field(default_factory=list[int])
    semantic_types: list[str] = field(default_factory=list[str])
    tenant_id: str = "default"


@dataclass
class IngestionContext:
    """Per-URI context provided to processors during ingestion.

    The platform builds this by looking up existing documents for each URI.
    Processors use it to decide: skip, re-process, or wipe-and-replace.
    """

    uri: str
    is_update: bool = False
    content_changed: bool | None = None
    plugin_version_changed: bool = False
    previous_doc_ids: list[int] = field(default_factory=list[int])
    previous_content_hash: str | None = None
    previous_plugin_version: str | None = None


@dataclass
class IngestionBundle:
    uris: list[str]
    events: list[IngestionEvent] = field(default_factory=list[IngestionEvent])
    contexts: dict[str, IngestionContext] = field(
        default_factory=dict[str, IngestionContext]
    )
    semantic_types: list[str] = field(default_factory=list[str])
    reliability_hint: float | None = None
    tenant_id: str = "default"
    storage: "StorageAdapter | None" = None
    # By-value ingestion (SPEC-012 STORY-006): inline content supplied by the
    # caller keyed by URI. When a URI appears here the processor uses this
    # content directly (no fetch). ``declared_media_types`` carries the caller's
    # declared media type for such items (required when content is present),
    # used for routing/filtering in place of the extension-based lookup.
    contents: dict[str, str] = field(default_factory=dict[str, str])
    declared_media_types: dict[str, str] = field(default_factory=dict[str, str])
    # Items that could not be read, each with the reason. A processor adds to the
    # failures of the bundle it is given, and goes on with the other items.
    failures: dict[str, str] = field(default_factory=dict[str, str])
    # The rest is filled in by the pipeline once the processors are done.
    # Items that no enabled processor accepts, each with its media type.
    unaccepted: dict[str, str] = field(default_factory=dict[str, str])
    # Processors that raised, each with the error.
    plugin_errors: dict[str, str] = field(default_factory=dict[str, str])
    # Items that at least one processor stored something for.
    stored_uris: list[str] = field(default_factory=list[str])
    # Items that were read and gave a processor nothing new to store.
    unchanged_uris: list[str] = field(default_factory=list[str])
    # Items that a processor may have stored part of before it raised, and that no
    # other processor stored.
    uncertain_uris: list[str] = field(default_factory=list[str])


class ResourceResolver:
    """Turns the URIs of a request into those of the documents to read."""

    @staticmethod
    def resolve(
        uris: list[str],
        inline_uris: set[str] | None = None,
        failures: dict[str, str] | None = None,
    ) -> list[str]:
        """Expand by-reference URIs into concrete file/http URIs.

        A URI reached more than once (listed twice, or listed next to its own
        directory) is returned once, at its first position, so that no processor
        writes the same document twice in one call. File URIs come back in their
        canonical spelling, so that two spellings of one path are one document.

        Args:
            uris: The URIs to resolve, in input order.
            inline_uris: URIs that carry inline by-value content (SPEC-012
                STORY-006). These are passed through verbatim — no scheme
                validation, no filesystem existence check, no fetch — because
                their content is already supplied out of band (e.g. a
                ``mem://note/42`` URI is a valid identity key, not a location).
            failures: Filled with the URI of each thing in a folder that can't be
                read, and with the reason. Without it, the first one is raised.
        """
        inline_uris = inline_uris or set()
        resolved: list[str] = []
        for uri in uris:
            if uri in inline_uris:
                resolved.append(uri)
                continue

            parsed = urlparse(uri)
            if parsed.scheme in ("http", "https"):
                resolved.append(uri)
                continue

            if parsed.scheme != "file":
                raise ValueError(f"Unsupported URI schema: {parsed.scheme} in {uri}")

            path = path_from_uri(uri)
            # A relative path would be looked up in the server's own folder.
            if not path.is_absolute() or not path.exists():
                raise FileNotFoundError(f"URI path does not exist: {uri}")

            if path.is_file():
                resolved.append(canonical_uri(uri))
            elif path.is_dir():
                next(path.iterdir(), None)  # Raises if it can't be listed.
                unreadable: dict[Path, OSError] = {}
                resolved.extend(
                    canonical_uri(found.as_uri())
                    for found in files_in(path, unreadable)
                )
                for entry, error in unreadable.items():
                    if failures is None:
                        raise error
                    entry_uri = canonical_uri(entry.as_uri())
                    if entry_uri not in inline_uris:
                        failures[entry_uri] = str(error)
        return list(dict.fromkeys(resolved))

    @staticmethod
    def resolve_each(
        uris: list[str], inline_uris: set[str] | None = None
    ) -> tuple[list[str], dict[str, str]]:
        """Resolve every URI that can be, so one bad item costs only itself.

        Returns:
            The resolved URIs, as :meth:`resolve` gives them, and the reason for
            each URI that could not be resolved, also for one inside a folder.
        """
        resolved: list[str] = []
        failures: dict[str, str] = {}
        for uri in uris:
            try:
                resolved += ResourceResolver.resolve([uri], inline_uris, failures)
            except (ValueError, OSError) as error:
                failures[uri] = str(error)
        return list(dict.fromkeys(resolved)), failures


class IngestionPipeline:
    """Two-phase ingestion pipeline with context-aware processing."""

    def __init__(
        self,
        registry: "PluginRegistry",
        storage: "StorageAdapter | None" = None,
        tenant_manager: "TenantStorageManager | None" = None,
    ):
        self.registry = registry
        self.storage = storage
        self.tenant_manager = tenant_manager
        self._turn_to_write = asyncio.Lock()

    def _build_contexts(
        self,
        uris: list[str],
        processor_name: str,
        processor_version: str,
        processor_record_types: list[str],
        storage: "StorageAdapter | None" = None,
    ) -> dict[str, IngestionContext]:
        """Build IngestionContext per URI by looking up existing docs."""
        contexts: dict[str, IngestionContext] = {}

        # Use provided storage, fall back to self.storage
        effective_storage = storage if storage is not None else self.storage

        if effective_storage is None:
            # No storage = no context (all fresh)
            for uri in uris:
                contexts[uri] = IngestionContext(uri=uri)
            return contexts

        for uri in uris:
            # Check each record type the processor declares
            all_previous_ids: list[int] = []
            prev_hash: str | None = None
            prev_version: str | None = None
            is_update = False

            for dt in processor_record_types:
                existing = effective_storage.lookup_existing_docs(
                    uri, processor_name, dt
                )
                if existing:
                    is_update = True
                    all_previous_ids.extend(doc["id"] for doc in existing)
                    # Use the most recent hash/version (last in list)
                    prev_hash = existing[-1].get("content_hash")
                    prev_version = existing[-1].get("plugin_version")

            version_changed = (
                prev_version is not None and prev_version != processor_version
            )

            contexts[uri] = IngestionContext(
                uri=uri,
                is_update=is_update,
                content_changed=None,  # Set by processor after hashing content
                plugin_version_changed=version_changed,
                previous_doc_ids=all_previous_ids,
                previous_content_hash=prev_hash,
                previous_plugin_version=prev_version,
            )

        return contexts

    @contextmanager
    def _tenant_storage(self, tenant_id: str) -> "Generator[StorageAdapter | None]":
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

        uris = [address_of(uri) for uri in uris]
        declared_media_types = {
            address_of(uri): media_type
            for uri, media_type in (declared_media_types or {}).items()
        }
        resolved_uris, failures = ResourceResolver.resolve_each(
            uris, inline_uris=set(contents)
        )

        if not resolved_uris:
            return IngestionBundle(uris=[], failures=failures) if failures else None

        with self._tenant_storage(tenant_id) as adapter:
            bundle = IngestionBundle(
                uris=resolved_uris,
                semantic_types=semantic_types or [],
                reliability_hint=reliability_hint,
                tenant_id=tenant_id,
                storage=adapter,
                contents=contents,
                declared_media_types=declared_media_types,
                failures=failures,
            )

            # Phase 1: each processor gets a bundle of its own, with the URIs whose
            # media type it supports. Without semantic types, only the processors for
            # any type (["*"]) get one.
            deliveries: list[tuple[IngestProcessor, IngestionBundle]] = []
            processors = self.registry.get_processors_for_semantic_types(
                semantic_types or []
            )

            for processor in processors:
                filtered_uris = filter_uris_by_media_type(
                    resolved_uris,
                    self.registry.get_media_types(processor),
                    declared=declared_media_types,
                )
                if not filtered_uris:
                    continue
                record_type_names = [dt.name for dt in processor.record_types]
                contexts = self._build_contexts(
                    filtered_uris,
                    processor.name,
                    processor.version,
                    record_type_names,
                    storage=adapter,
                )
                # Create a per-processor bundle with filtered URIs — no shared state.
                # Inline content / declared media types are narrowed to this
                # processor's filtered URIs so it only sees what it received.
                proc_bundle = IngestionBundle(
                    uris=filtered_uris,
                    contexts=contexts,
                    semantic_types=bundle.semantic_types,
                    reliability_hint=bundle.reliability_hint,
                    tenant_id=tenant_id,
                    storage=adapter,
                    contents={u: contents[u] for u in filtered_uris if u in contents},
                    declared_media_types={
                        u: declared_media_types[u]
                        for u in filtered_uris
                        if u in declared_media_types
                    },
                )
                deliveries.append((processor, proc_bundle))

            accepted_uris = {uri for _, sent in deliveries for uri in sent.uris}
            bundle.unaccepted = {
                uri: declared_media_types.get(uri) or get_media_type(uri)
                for uri in resolved_uris
                if uri not in accepted_uris
            }
            await self._run_processors(deliveries, bundle)

            # Phase 2: Broadcast collected events to observers (with filtering)
            await self._broadcast_events(bundle.events)

            return bundle

    async def _run_processor(
        self, processor: "IngestProcessor", bundle: IngestionBundle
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

    async def _run_processors(
        self,
        deliveries: "list[tuple[IngestProcessor, IngestionBundle]]",
        bundle: IngestionBundle,
    ) -> None:
        """Hand each processor its bundle, and record the outcome on ``bundle``.

        A processor that raises is logged and named in ``plugin_errors``. What
        the others stored still counts, and still reaches the observers.
        """
        outcomes = await asyncio.gather(
            *(self._run_processor(processor, sent) for processor, sent in deliveries),
            return_exceptions=True,
        )
        stored: set[str] = set()
        uncertain: set[str] = set()
        for (processor, sent), outcome in zip(deliveries, outcomes, strict=True):
            bundle.failures.update(sent.failures)
            if isinstance(outcome, Exception):
                logger.error("Processor '%s' failed", processor.name, exc_info=outcome)
                bundle.plugin_errors[processor.name] = (
                    f"{type(outcome).__name__}: {outcome}"
                )
                uncertain.update(sent.uris)
                continue
            if isinstance(outcome, BaseException):
                raise outcome
            for event in outcome or []:  # A plugin may return None for nothing.
                bundle.events.append(event)
                stored.update(event.uris)

        # One processor storing an item is enough. Otherwise one that could not
        # read it, or that raised, matters more than one that had no use for it.
        for uri in bundle.uris:
            if uri in stored:
                bundle.stored_uris.append(uri)
                bundle.failures.pop(uri, None)
            elif uri in uncertain and uri not in bundle.failures:
                bundle.uncertain_uris.append(uri)
            elif uri not in bundle.failures and uri not in bundle.unaccepted:
                bundle.unchanged_uris.append(uri)

    async def _broadcast_events(self, events: list[IngestionEvent]) -> None:
        """Phase 2: broadcast collected events to observers, honoring each
        observer's ``EventFilter``.

        Shared by :meth:`ingest` (raw path) and :meth:`ingest_structured`
        (structured push) so both drive the same subscription-by-record_type
        (plus plugin / semantic_type) filtering. A ``None`` filter is a fire
        hose; an observer whose filter matches nothing is skipped entirely.

        The records are already stored when this runs, so an observer that
        raises is logged and never turns the write into a reported failure or
        keeps the other observers from running.
        """
        notices: list[tuple[IngestObserver, list[IngestionEvent]]] = []
        for observer in self.registry.get_ingest_observers():
            ef = self.registry.get_event_filter(observer)
            if ef is None:
                # Fire hose — send all events
                filtered = events
            else:
                filtered = [
                    e
                    for e in events
                    if (ef.plugins is None or e.plugin in ef.plugins)
                    and (ef.record_types is None or e.record_type in ef.record_types)
                    and (
                        ef.semantic_types is None
                        or any(st in ef.semantic_types for st in e.semantic_types)
                    )
                ]
                if not filtered:
                    continue  # Skip observer entirely if nothing matches

            notices.append((observer, filtered))

        outcomes = await asyncio.gather(
            *(self._notify(observer, heard) for observer, heard in notices),
            return_exceptions=True,
        )
        for (observer, _), outcome in zip(notices, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.error(
                    "Observer '%s' failed on completed ingestion",
                    observer.name,
                    exc_info=outcome,
                )
            elif isinstance(outcome, BaseException):
                raise outcome

    @staticmethod
    async def _notify(observer: "IngestObserver", events: list[IngestionEvent]) -> None:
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

        results: list[WrittenRecord | RefusedRecord] = []
        events: list[IngestionEvent] = []

        # One batch at a time, so that an older record can't replace a newer one
        # whose text was embedded sooner.
        async with self._turn_to_write:
            with self._tenant_storage(tenant_id) as adapter:
                written = [
                    await self._write_structured_record(record, adapter, tenant_id)
                    for record in records
                ]

        for record, (event, errors) in zip(records, written, strict=True):
            if event is None:
                # Records are external JSON, so even the shape is not guaranteed.
                fields: JsonObject = record if is_json_object(record) else {}
                results.append(
                    {
                        "uri": fields.get("uri"),
                        "record_type": fields.get("record_type"),
                        "status": "error",
                        "errors": errors,
                    }
                )
            else:
                results.append(
                    {
                        "uri": record["uri"],
                        "record_type": record["record_type"],
                        "status": "written",
                        "doc_id": event.doc_ids[0],
                    }
                )
                events.append(event)

        # Phase 2: same observer broadcast as ingest (record_type filtering).
        await self._broadcast_events(events)
        return results

    async def _write_structured_record(
        self, record: Any, adapter: "StorageAdapter | None", tenant_id: str
    ) -> tuple[IngestionEvent | None, list[str]]:
        """Write one pushed record; return its event, or None and its errors.

        Never raises for a problem with one record. Each write is its own
        transaction, so a failure leaves nothing of this record behind.
        """
        # Imported lazily to avoid a circular import (toolkit imports this
        # module for IngestionContext / RecordTypeSpec).
        from team_mind_mcp.storage import SENT_TEXT
        from team_mind_mcp.toolkit import (
            RecordValidationError,
            text_to_embed,
            validate_record,
            write_record,
        )

        errors = validate_record(record, RECORD_SCHEMA)
        if errors:
            return None, errors
        uri, record_type = canonical_uri(record["uri"]), record["record_type"]
        if not uri:
            return None, ["A record requires a non-empty 'uri'."]

        spec = self.registry.get_submittable_spec(record_type)
        if spec is None:
            return None, [f"Record type '{record_type}' is not submittable."]

        try:
            errors = validate_record(record["payload"], spec.schema)
            if errors:
                return None, errors
            if SENT_TEXT in record["payload"]:
                return None, [f"{SENT_TEXT}: this name is reserved for Team Mind."]
            text = text_to_embed(record["payload"], spec)
            vector = None if text is None else await asyncio.to_thread(embed_text, text)
            # Idempotency context (insert vs. update in place), reusing the
            # existing per-URI context builder against the tenant adapter.
            contexts = self._build_contexts(
                [uri], spec.plugin, "0.0.0", [record_type], storage=adapter
            )
            doc_id = write_record(
                adapter,
                record_type,
                record["payload"],
                uri,
                spec=spec,
                reliability_hint=record.get("reliability_hint"),
                context=contexts[uri],
                vector=vector,
            )
        except RecordValidationError as exc:
            return None, exc.errors
        except Exception as exc:
            logger.exception("Structured record '%s' could not be written", uri)
            return None, [f"Not written: {type(exc).__name__}: {exc}"]

        event = IngestionEvent(
            plugin=spec.plugin,
            record_type=record_type,
            uris=[uri],
            doc_ids=[doc_id],
            # A pushed record carries no input semantic_type — routing on this
            # path is by record_type (SPEC-012 three-type vocabulary).
            # Observers subscribe by record_type.
            semantic_types=[],
            tenant_id=tenant_id,
        )
        return event, []
