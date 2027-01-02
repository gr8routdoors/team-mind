"""The one way to store a source: a file, a page or a text that was sent in.

A plugin says how a source is read, and how it is parsed into a document and its
segments. What is the same for every plugin is done here: leaving out what is stored
already, replacing the old version in one step, and keeping the feedback on what is
still there. The newest version also wins when several requests or programs store the
same source at once.
"""

import asyncio
import logging
from collections import Counter, deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import TypeAlias
from weakref import WeakValueDictionary

from team_mind_mcp.embedding import content_hash, embed_in_background
from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.media_types import get_media_type
from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionEvent,
    IngestProcessor,
    RecordTypeSpec,
)
from team_mind_mcp.revisions import Piece, match_pieces
from team_mind_mcp.storage import (
    DocumentDraft,
    RecordDraft,
    RecordKey,
    SegmentDraft,
    SentText,
    SourceChangedError,
    SourceDraft,
    StorageAdapter,
    StoredSegment,
    StoredSource,
)
from team_mind_mcp.toolkit import (
    RecordValidationError,
    canonical_json,
    prepare_record,
    text_to_embed,
    validate_record,
)

logger = logging.getLogger(__name__)

# How often a source is read when other programs store something else for it each time.
_MOST_TIMES_OVERTAKEN = 5


@dataclass(frozen=True, kw_only=True)
class ParsedSegment:
    """A part of a source that is to be found and rated by itself."""

    uri: str
    record_type: str
    payload: JsonObject


@dataclass(frozen=True, kw_only=True)
class ParsedSource:
    """What a plugin makes of a source: a document's payload, and its segments."""

    payload: JsonObject
    segments: Sequence[ParsedSegment]


# Returns the text at a URI.
ReadSource: TypeAlias = Callable[[str], Awaitable[str]]

# Turns a URI and its text into what is to be stored.
ParseSource: TypeAlias = Callable[[str, str], ParsedSource]


@dataclass
class StoredSources:
    """The sources that a plugin stored from a bundle, and the ids of their records."""

    bundle: IngestionBundle
    processor: IngestProcessor
    uris: list[str] = field(default_factory=list[str])
    ids_by_type: dict[str, list[int]] = field(default_factory=dict[str, list[int]])

    def add(self, uri: str, records: Sequence[tuple[str, int]]) -> None:
        """Note a source that was stored, with the type and the id of each record."""
        self.uris.append(uri)
        for record_type, record_id in records:
            self.ids_by_type.setdefault(record_type, []).append(record_id)

    def events(self) -> list[IngestionEvent]:
        """Return an event for each record type of the plugin, if anything was stored.

        A type without new records gets one too, because its old ones may be gone.
        """
        if not self.uris:
            return []
        return [
            IngestionEvent(
                plugin=self.processor.name,
                record_type=spec.name,
                uris=list(self.uris),
                doc_ids=self.ids_by_type.get(spec.name, []),
                semantic_types=self.bundle.semantic_types,
                tenant_id=self.bundle.tenant_id,
            )
            for spec in self.processor.record_types
        ]


async def store_sources(
    bundle: IngestionBundle,
    processor: IngestProcessor,
    *,
    document_type: str,
    read: ReadSource,
    parse: ParseSource,
) -> StoredSources:
    """Store each source of a bundle that isn't stored in this version yet.

    A new version replaces the old one as a whole or not at all. Each of its segments
    takes over the feedback on the old segment that it was. Requests for the same
    source take turns, because reading and embedding take a while. Otherwise a newer
    short text could be stored first, and then be replaced by an older long one.

    A source that fails is noted in ``bundle.failures``, and the others go on.

    Args:
        bundle: What to store, and where.
        processor: The plugin that stores it.
        document_type: The record type of the documents.
        read: Returns the text at a URI. It isn't called for a text that was sent in.
        parse: Turns a URI and its text into the document's payload and the segments.

    Raises:
        RuntimeError: The bundle has no storage.
    """
    if bundle.storage is None:
        raise RuntimeError(
            "bundle.storage must be set before calling process_bundle; "
            "use IngestionPipeline.ingest() to ensure storage is injected"
        )
    writer = _SourceWriter(
        bundle, bundle.storage, processor, document_type, read, parse
    )
    async with _turn_for(bundle, processor):
        return await writer.store()


# The sources that are being stored, by plugin, tenant and URI. A plugin is told apart
# by its ``id()``, which can't be used again while one of its requests holds the lock.
_turns: WeakValueDictionary[tuple[int, str, str], asyncio.Lock] = WeakValueDictionary()


@asynccontextmanager
async def _turn_for(
    bundle: IngestionBundle, processor: IngestProcessor
) -> AsyncGenerator[None]:
    """Wait until the plugin is done with these sources, and keep them until the end."""
    async with AsyncExitStack() as turns:
        # In one order for all, so that no two requests wait for each other.
        for uri in sorted(set(bundle.uris)):
            source = (id(processor), bundle.tenant_id, uri)
            turn = _turns.setdefault(source, asyncio.Lock())
            await turns.enter_async_context(turn)
        yield


class _SourceWriter:
    """Stores the sources of one bundle."""

    def __init__(
        self,
        bundle: IngestionBundle,
        storage: StorageAdapter,
        processor: IngestProcessor,
        document_type: str,
        read: ReadSource,
        parse: ParseSource,
    ) -> None:
        self._bundle = bundle
        self._storage = storage
        self._processor = processor
        self._document_type = document_type
        self._read = read
        self._parse = parse
        # A plugin that was never registered has specs without a plugin name.
        self._specs = {
            spec.name: replace(spec, plugin=processor.name)
            for spec in processor.record_types
        }

    async def store(self) -> StoredSources:
        """Store all of them, and return those that were new or had changed."""
        stored = StoredSources(self._bundle, self._processor)
        failures = self._bundle.failures
        waiting = deque(self._bundle.uris)
        times_overtaken: Counter[str] = Counter()
        while waiting:
            uri = waiting.popleft()
            try:
                # Look first, so that what others store from here on is noticed.
                old = await self._storage.find_source(self._key_of(uri))
                text = await self._text_of(uri)
            except Exception as error:
                failures[uri] = f"it could not be read: {error}"
                continue
            try:
                records = await self._replace(old, uri, text)
            except SourceChangedError:
                times_overtaken[uri] += 1
                if times_overtaken[uri] < _MOST_TIMES_OVERTAKEN:
                    waiting.append(uri)  # Read it again, after the others.
                else:
                    logger.warning("Other programs keep storing '%s'", uri)
                    failures[uri] = (
                        "it could not be stored: other programs keep storing it"
                    )
            except Exception as error:
                logger.exception("'%s' could not be stored", uri)
                failures[uri] = f"it could not be stored: {error}"
            else:
                if records:
                    stored.add(uri, records)
        return stored

    def _key_of(self, uri: str) -> RecordKey:
        return RecordKey(uri, self._processor.name, self._document_type)

    async def _text_of(self, uri: str) -> str:
        """Return the text that was sent in, or read the source if there is none."""
        if uri in self._bundle.contents:
            return self._bundle.contents[uri]
        return await self._read(uri)

    async def _replace(
        self, old: StoredSource, uri: str, text: str
    ) -> list[tuple[str, int]]:
        """Put a text in place of the earlier versions of its source.

        Args:
            old: What was stored for the source before its text was read.
            uri: The source.
            text: Its text now.

        Returns:
            The type and the id of each new record, or nothing if this version was
            stored already.

        Raises:
            SourceChangedError: Another program has stored a version meanwhile, which
                may be newer than what was read here.
        """
        source_hash = content_hash(text)
        if self._is_version_of(old, source_hash):
            return []
        source = self._parse(uri, text)
        document = self._draft_document(uri, source.payload, source_hash)
        records = await self._draft_records(uri, source.segments)

        while not self._is_version_of(old, source_hash):
            try:
                return await self._store_over(old, document, records)
            except SourceChangedError:
                old = await self._storage.find_source(document.key)
                # Nothing is newer than a text that was sent in, so that tries again.
                was_read = uri not in self._bundle.contents
                if was_read and not self._is_version_of(old, source_hash):
                    raise
        return []

    async def _store_over(
        self, old: StoredSource, document: DocumentDraft, records: list[RecordDraft]
    ) -> list[tuple[str, int]]:
        """Store a source in place of an old version, as :meth:`_replace` says."""
        # The pipeline drops the old text of a source that was read too, but only after
        # the last source. What was sent in is for the pipeline to keep.
        was_sent_in = document.key.uri in self._bundle.contents
        sent = None if was_sent_in else SentText(None, replaces={})
        segments = self._find_predecessors(old.segments, records)
        saved = await self._storage.replace_source(
            SourceDraft(document, segments, sent), replacing=old.revision
        )
        record_types = [record.key.record_type for record in records]
        return [
            (self._document_type, saved.document_id),
            *zip(record_types, saved.segment_ids, strict=True),
        ]

    def _is_version_of(self, stored: StoredSource, source_hash: str) -> bool:
        """Whether this version of a source is stored, by this version of the plugin."""
        return any(
            version.content_hash == source_hash
            and version.plugin_version == self._processor.version
            for version in stored.versions
        )

    def _spec_of(self, record_type: str) -> RecordTypeSpec:
        if record_type not in self._specs:
            raise ValueError(
                f"Plugin '{self._processor.name}' doesn't declare the record type "
                f"'{record_type}'"
            )
        return self._specs[record_type]

    def _draft_document(
        self, uri: str, payload: JsonObject, source_hash: str
    ) -> DocumentDraft:
        errors = validate_record(payload, self._spec_of(self._document_type).schema)
        if errors:
            raise RecordValidationError(self._document_type, errors)
        return DocumentDraft(
            key=self._key_of(uri),
            metadata=payload,
            content_hash=source_hash,
            plugin_version=self._processor.version,
            semantic_type=self._semantic_type,
            media_type=self._media_type_of(uri),
        )

    async def _draft_records(
        self, uri: str, segments: Sequence[ParsedSegment]
    ) -> list[RecordDraft]:
        """Make a source's segments ready to be stored, with their vectors."""
        records = [
            prepare_record(
                RecordKey(segment.uri, self._processor.name, segment.record_type),
                segment.payload,
                self._spec_of(segment.record_type),
                reliability_hint=self._bundle.reliability_hint,
                plugin_version=self._processor.version,
                semantic_type=self._semantic_type,
                media_type=self._media_type_of(uri),
            )
            for segment in segments
        ]
        texts = [
            text_to_embed(segment.payload, self._spec_of(segment.record_type))
            for segment in segments
        ]
        vectors = iter(
            await embed_in_background([text for text in texts if text is not None])
        )
        return [
            record if text is None else replace(record, vector=next(vectors))
            for record, text in zip(records, texts, strict=True)
        ]

    @property
    def _semantic_type(self) -> str:
        return ",".join(self._bundle.semantic_types)

    def _media_type_of(self, uri: str) -> str:
        """Return what the sender says it is, or else what the URI's extension says."""
        return self._bundle.declared_media_types.get(uri) or get_media_type(uri)

    def _find_predecessors(
        self, old: Sequence[StoredSegment], new: Sequence[RecordDraft]
    ) -> list[SegmentDraft]:
        """Tell for each new segment which old one it was, to take over its feedback."""
        matches = match_pieces(
            [self._piece_of(each.record_type, each.metadata) for each in old],
            [self._piece_of(each.key.record_type, each.metadata) for each in new],
        )
        return [
            SegmentDraft(record, takes_over=None if match is None else old[match].id)
            for record, match in zip(new, matches, strict=True)
        ]

    def _piece_of(self, record_type: str, payload: JsonObject) -> Piece:
        """Return what a segment is recognized by: its text, or else all of it."""
        spec = self._specs.get(record_type)
        text = text_to_embed(payload, spec) if spec else None
        if text is None:
            return Piece(record_type, canonical_json(payload), is_text=False)
        return Piece(record_type, text)
