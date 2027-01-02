"""The built-in plugin that stores Markdown by paragraph, and searches all records."""

import asyncio
import json
import logging
import re
from collections import Counter
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from weakref import WeakValueDictionary

from mcp.types import TextContent, Tool

from team_mind_mcp.embedding import content_hash, embed_in_background
from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.media_types import get_media_type
from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionEvent,
    IngestProcessor,
    RecordTypeSpec,
    ToolProvider,
)
from team_mind_mcp.revisions import match_pieces
from team_mind_mcp.search import (
    METADATA_FILTERS_OPTION,
    TENANT_IDS_OPTION,
    search_tenants,
)
from team_mind_mcp.sources import read_source
from team_mind_mcp.storage import SearchFilters, SegmentFeedback, StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.toolkit import (
    RecordValidationError,
    validate_record,
    write_record,
)

logger = logging.getLogger(__name__)

# How many records semantic_search returns when the caller doesn't say.
_DEFAULT_LIMIT = 5

# How often a file is read when other programs store something else for it each time.
_MOST_TIMES_OVERTAKEN = 5


def _paragraphs(content: str) -> list[str]:
    """Split a text at its blank lines, which may hold spaces or a carriage return."""
    pieces = re.split(r"\n\s*\n", content)
    return [piece.strip() for piece in pieces if piece.strip()]


class MarkdownPlugin(ToolProvider, IngestProcessor):
    """Parses markdown resources, generates embeddings, and exposes semantic search."""

    def __init__(self, tenant_manager: TenantStorageManager):
        self.tenant_manager = tenant_manager
        self._turns: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )

    @property
    def name(self) -> str:
        return "markdown_plugin"

    @property
    def version(self) -> str:
        return "1.1.0"

    @property
    def supported_media_types(self) -> list[str]:
        return ["text/markdown", "text/plain"]

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return [
            RecordTypeSpec(
                name="markdown_source",
                description="A parent document representing the source markdown file.",
                schema={
                    "type": "object",
                    "properties": {
                        "source_uri": {
                            "type": "string",
                            "description": "The original file URI.",
                        },
                        "chunk_count": {
                            "type": "integer",
                            "description": "Number of paragraph chunks.",
                        },
                    },
                    "required": ["source_uri", "chunk_count"],
                },
            ),
            RecordTypeSpec(
                name="markdown_chunk",
                description=(
                    "A paragraph-level chunk extracted from a markdown document."
                ),
                schema={
                    "type": "object",
                    "properties": {
                        "chunk": {
                            "type": "string",
                            "description": "The text content of the chunk.",
                        },
                    },
                    "required": ["chunk"],
                },
                embed_source=["chunk"],
            ),
        ]

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="semantic_search",
                description=(
                    "Search the knowledge base using semantic document similarity, or "
                    "list the records with the best scores when there is no query. "
                    "Each result names the tenant that it belongs to."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": (
                                "The search query text. Leave it out to rank the "
                                "records by their score."
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "default": _DEFAULT_LIMIT,
                            "description": (
                                f"Maximum number of results (default {_DEFAULT_LIMIT})."
                            ),
                        },
                        "plugins": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Filter results to these plugins only.",
                        },
                        "record_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Filter results to these document types only."
                            ),
                        },
                        "metadata_filters": METADATA_FILTERS_OPTION,
                        "tenant_ids": TENANT_IDS_OPTION,
                    },
                },
            )
        ]

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        if name != "semantic_search":
            raise ValueError(f"Unsupported tool: {name}")

        query: str | None = arguments.get("query")
        if query is not None and not query.strip():
            raise ValueError(
                "query is empty; leave it out to rank the records by their score"
            )

        found = await search_tenants(
            self.tenant_manager,
            query,
            limit=int(arguments.get("limit", _DEFAULT_LIMIT)),
            tenant_ids=arguments.get("tenant_ids"),
            filters=SearchFilters(
                plugins=arguments.get("plugins"),
                record_types=arguments.get("record_types"),
                metadata=arguments.get("metadata_filters"),
            ),
        )
        return [TextContent(type="text", text=json.dumps(found, indent=2))]

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        """Read URIs from bundle, chunk them, embed, and store.

        Reading and embedding take a while, so requests for the same URI take turns.
        Otherwise a newer short text could be stored first, and then be replaced by
        an older long one.
        """
        async with self._turn_for(bundle):
            return await self._process(bundle)

    @asynccontextmanager
    async def _turn_for(self, bundle: IngestionBundle) -> AsyncGenerator[None]:
        """Wait until nothing else works on these URIs, and keep them until the end."""
        async with AsyncExitStack() as turns:
            # In one order for all, so that no two requests wait for each other.
            for uri in sorted(set(bundle.uris)):
                turn = self._turns.setdefault((bundle.tenant_id, uri), asyncio.Lock())
                await turns.enter_async_context(turn)
            yield

    async def _process(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        if bundle.storage is None:
            raise RuntimeError(
                "bundle.storage must be set before calling process_bundle; "
                "use IngestionPipeline.ingest() to ensure storage is injected"
            )
        processed_uris: list[str] = []
        doc_ids: list[int] = []
        parent_doc_ids: list[int] = []

        waiting = list(reversed(bundle.uris))
        times_overtaken: Counter[str] = Counter()
        while waiting:
            uri = waiting.pop()
            # By-value content (SPEC-012 STORY-006): when the caller supplied
            # inline content for this URI, use it directly — no fetch. Otherwise
            # read the file or web page that it names.
            try:
                stored_before = bundle.storage.lookup_existing_docs(
                    uri, self.name, "markdown_source"
                )
                if uri in bundle.contents:
                    content = bundle.contents[uri]
                else:
                    content = await read_source(uri, accept_html=False)
            except Exception as error:
                bundle.failures[uri] = f"it could not be read: {error}"
                continue

            # Prefer the caller-declared media type for inline items (their URI
            # carries no extension to infer from); fall back to extension-based
            # resolution for by-reference items.
            media_type = bundle.declared_media_types.get(uri) or get_media_type(uri)

            source_hash = content_hash(content)
            chunks = _paragraphs(content)

            try:
                if self._is_stored(bundle.storage, uri, source_hash):
                    continue
                vectors = await embed_in_background(chunks)
                # Until the new version is stored whole, the old one stays.
                with bundle.storage.transaction():
                    # Another program may have stored this version just now.
                    if self._is_stored(bundle.storage, uri, source_hash):
                        continue
                    # Or another one, which may be newer than what was read here.
                    stored_now = bundle.storage.lookup_existing_docs(
                        uri, self.name, "markdown_source"
                    )
                    if uri not in bundle.contents and stored_now != stored_before:
                        times_overtaken[uri] += 1
                        if times_overtaken[uri] == _MOST_TIMES_OVERTAKEN:
                            raise RuntimeError("other programs keep storing it")
                        waiting.insert(0, uri)  # Read it again, after the others.
                        continue
                    old_segments = bundle.storage.read_segment_feedback(
                        uri, plugin=self.name, record_type="markdown_source"
                    )
                    bundle.storage.delete_by_uri(
                        uri, plugin=self.name, record_type="markdown_source"
                    )
                    parent_id, chunk_ids = self._store(
                        bundle.storage,
                        bundle,
                        uri,
                        chunks,
                        vectors,
                        source_hash,
                        media_type,
                    )
                    self._keep_feedback(bundle.storage, old_segments, chunks, chunk_ids)
                    if uri not in bundle.contents:
                        # The pipeline does this too, but only after the last source.
                        bundle.storage.keep_sent_text(uri, self.name, None, outdated={})
            except Exception as error:
                logger.exception("'%s' could not be stored", uri)
                bundle.failures[uri] = f"it could not be stored: {error}"
                continue

            doc_ids.extend(chunk_ids)
            processed_uris.append(uri)
            parent_doc_ids.append(parent_id)
            await bundle.storage.let_others_write()

        if processed_uris:
            return [
                IngestionEvent(
                    plugin=self.name,
                    record_type="markdown_source",
                    uris=processed_uris,
                    doc_ids=parent_doc_ids,
                    semantic_types=bundle.semantic_types,
                    tenant_id=bundle.tenant_id,
                ),
                IngestionEvent(
                    plugin=self.name,
                    record_type="markdown_chunk",
                    uris=processed_uris,
                    doc_ids=doc_ids,
                    semantic_types=bundle.semantic_types,
                    tenant_id=bundle.tenant_id,
                ),
            ]
        return []

    def _is_stored(self, storage: StorageAdapter, uri: str, source_hash: str) -> bool:
        """Whether this version of a source is stored, by this version of the plugin."""
        return any(
            document["content_hash"] == source_hash
            and document["plugin_version"] == self.version
            for document in storage.lookup_existing_docs(
                uri, self.name, "markdown_source"
            )
        )

    def _keep_feedback(
        self,
        storage: StorageAdapter,
        old_segments: list[SegmentFeedback],
        chunks: list[str],
        chunk_ids: list[int],
    ) -> None:
        """Give each new chunk the feedback on the old one that it was."""
        if not any(segment["feedback"] for segment in old_segments):
            return
        old_chunks = [segment["metadata"]["chunk"] for segment in old_segments]
        for chunk_id, match in zip(
            chunk_ids, match_pieces(old_chunks, chunks), strict=True
        ):
            feedback = None if match is None else old_segments[match]["feedback"]
            if feedback:
                storage.restore_feedback(chunk_id, feedback)

    def _store(
        self,
        storage: StorageAdapter,
        bundle: IngestionBundle,
        uri: str,
        chunks: list[str],
        vectors: list[list[float]],
        source_hash: str,
        media_type: str,
    ) -> tuple[int, list[int]]:
        """Store a source as a parent document with a segment for each chunk.

        ``storage`` is the bundle's, which is known to be there by now. Returns the
        parent's id and the segments' ids.
        """
        # A plugin that was never registered has specs without a plugin name.
        specs = {
            spec.name: replace(spec, plugin=self.name) for spec in self.record_types
        }
        semantic_type = ",".join(bundle.semantic_types)

        # A parent has no vector and no weight, so write_record is not for it.
        payload = {"source_uri": uri, "chunk_count": len(chunks)}
        if "markdown_source" in specs:
            errors = validate_record(payload, specs["markdown_source"].schema)
            if errors:
                raise RecordValidationError("markdown_source", errors)
        parent_id = storage.save_parent(
            uri=uri,
            plugin=self.name,
            record_type="markdown_source",
            metadata=payload,
            content_hash=source_hash,
            plugin_version=self.version,
            semantic_type=semantic_type,
            media_type=media_type,
        )
        chunk_ids = [
            write_record(
                storage,
                "markdown_chunk",
                {"chunk": chunk},
                f"{uri}#chunk-{number}",
                spec=specs["markdown_chunk"],
                reliability_hint=bundle.reliability_hint,
                parent_id=parent_id,
                semantic_type=semantic_type,
                media_type=media_type,
                plugin_version=self.version,
                vector=vector,
            )
            for number, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True))
        ]
        return parent_id, chunk_ids
