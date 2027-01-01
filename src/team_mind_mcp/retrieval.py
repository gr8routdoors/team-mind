"""The tools that search stored records, and read documents and segments back."""

import asyncio
import json
import urllib.parse
from collections.abc import Mapping, Sequence
from typing import Any, TypedDict, Unpack

from mcp.types import TextContent, Tool

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.file_uris import canonical_uri, enclosing_uris
from team_mind_mcp.json_types import JsonObject, JsonSchema
from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.sources import read_source
from team_mind_mcp.storage import (
    SENT_TEXT,
    DocumentWithSegments,
    MetadataFilters,
    ParentDocument,
    Segment,
    SimilarityHit,
    StorageAdapter,
)
from team_mind_mcp.tenant_manager import TenantStorageManager

_LIVE_SCHEMES = ("file", "http", "https")

# How many records retrieve_documents returns when the caller doesn't say.
_DEFAULT_LIMIT = 10

# The metadata that holds a whole text.
_FULL_TEXT_KEYS = (SENT_TEXT, "local_payload")

# The option of a search tool that says where to look.
TENANT_IDS_OPTION: JsonSchema = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Search these tenants only (default: all tenants).",
}

# The option of a search tool that keeps to records with certain metadata.
METADATA_FILTERS_OPTION: JsonSchema = {
    "type": "object",
    "additionalProperties": {"type": ["string", "number", "boolean"]},
    "description": (
        "Return only records whose metadata has each of these fields with exactly "
        "this value. Field names can hold letters, digits and underscores."
    ),
}

# The option of a tool that reads what one tenant has stored under a URI.
_TENANT_ID_OPTION: JsonSchema = {
    "type": "string",
    "default": "default",
    "description": (
        "Tenant to read from, such as the tenant_id of a search result. Defaults to "
        "'default'."
    ),
}


class SearchFilters(TypedDict, total=False):
    """What the records that a search finds have in common."""

    plugins: list[str] | None
    record_types: list[str] | None
    metadata_filters: MetadataFilters | None


async def search_tenants(
    tenant_manager: TenantStorageManager,
    query: str | None,
    *,
    limit: int,
    tenant_ids: list[str] | None = None,
    **filters: Unpack[SearchFilters],
) -> list[JsonObject]:
    """The best records of several tenants, without the whole texts they hold.

    Args:
        tenant_manager: The storage of every tenant.
        query: What the records should be about, or None to rank them by score.
        limit: How many records to return.
        tenant_ids: The tenants to search, or None for all of them.
        **filters: The filters that the ``StorageAdapter`` searches take.

    Raises:
        ValueError: A tenant's search index is from an older version.
    """
    if query is None:
        results = tenant_manager.query_across_tenants(
            lambda storage: storage.retrieve_by_weight(limit=limit, **filters),
            sort_key="weight_rank",
            sort_descending=True,
            tenant_ids=tenant_ids,
            limit=limit,
        )
    else:
        vector = await asyncio.to_thread(embed_text, query)
        outdated: list[StorageAdapter] = []

        def search(storage: StorageAdapter) -> list[SimilarityHit]:
            if storage.has_outdated_vectors():
                outdated.append(storage)
                return []
            return storage.retrieve_by_vector_similarity(vector, limit=limit, **filters)

        results = tenant_manager.query_across_tenants(
            search, tenant_ids=tenant_ids, limit=limit
        )
        if outdated:
            raise ValueError(
                "The search index is from an older version of Team Mind. Run "
                "`team-mind-mcp reindex` once to rebuild it. Until then, records can "
                "only be ranked by their score."
            )
    return without_full_text(results)


class DocumentRetrievalPlugin(ToolProvider):
    """Reads back documents that Team Mind has stored.

    Only a URI that names a stored document can be read. A document that was
    ingested by reference is read live from its source. Content that was sent in
    is answered from the stored copy, whatever its URI looks like.

    Args:
        tenant_manager: The storage of every tenant.
        registry: Tells which record types are read from a source rather than
            sent in by callers.
    """

    def __init__(self, tenant_manager: TenantStorageManager, registry: PluginRegistry):
        self.tenant_manager = tenant_manager
        self.registry = registry

    @property
    def name(self) -> str:
        return "retrieval_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="retrieve_documents",
                description=(
                    "Search stored documents. Use 'vector' mode for semantic "
                    "similarity (requires query_text), or 'weight' mode for "
                    "recency/usage ranked retrieval (no query_text needed). Each "
                    "result names the tenant that it belongs to."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "query_text": {
                            "type": "string",
                            "description": "Search query (required for vector mode).",
                        },
                        "query_mode": {
                            "type": "string",
                            "enum": ["vector", "weight"],
                            "description": (
                                "Use 'vector' for semantic similarity search (requires "
                                "query_text), 'weight' for recency/usage ranked "
                                "retrieval (no query_text needed)."
                            ),
                        },
                        "metadata_filters": METADATA_FILTERS_OPTION,
                        "limit": {
                            "type": "integer",
                            "default": _DEFAULT_LIMIT,
                            "description": (
                                f"Maximum number of results (default {_DEFAULT_LIMIT})."
                            ),
                        },
                        "tenant_ids": TENANT_IDS_OPTION,
                    },
                    "required": [],
                },
            ),
            Tool(
                name="get_full_document",
                description=(
                    "Retrieve the complete content of everything stored under a "
                    "URI: the document's text, and each record saved there."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "uri": {
                            "type": "string",
                            "description": "The URI the document was ingested under.",
                        },
                        "tenant_id": _TENANT_ID_OPTION,
                    },
                    "required": ["uri"],
                },
            ),
            Tool(
                name="get_document_segments",
                description=(
                    "List a stored document's segments in order, with each "
                    "segment's score and their combined score. Takes the URI of "
                    "the document or of any of its segments."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "uri": {
                            "type": "string",
                            "description": "The URI of a document or a segment.",
                        },
                        "tenant_id": _TENANT_ID_OPTION,
                    },
                    "required": ["uri"],
                },
            ),
        ]

    async def _retrieve_documents(self, arguments: JsonObject) -> list[TextContent]:
        """Handle the retrieve_documents tool call."""
        by_weight = arguments.get("query_mode") == "weight"
        query_text: str | None = arguments.get("query_text")

        if not by_weight and not (query_text or "").strip():
            raise ValueError("query_text is required for vector mode")
        listed = await search_tenants(
            self.tenant_manager,
            None if by_weight else query_text,
            limit=int(arguments.get("limit", _DEFAULT_LIMIT)),
            tenant_ids=arguments.get("tenant_ids"),
            metadata_filters=arguments.get("metadata_filters"),
        )
        return [TextContent(type="text", text=json.dumps(listed))]

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        if name == "retrieve_documents":
            return await self._retrieve_documents(arguments)
        if name not in ("get_document_segments", "get_full_document"):
            raise ValueError(f"Unsupported tool: {name}")

        uri: str | None = arguments.get("uri")
        tenant_id: str = arguments.get("tenant_id", "default")
        address, documents = self._find_stored(uri, tenant_id)
        if name == "get_document_segments":
            document = _pick_segments(documents)
            return [TextContent(type="text", text=json.dumps(document))]
        texts = await self._read(address, documents)
        return [TextContent(type="text", text=text) for text in texts]

    def _find_stored(
        self, uri: str | None, tenant_id: str
    ) -> tuple[str, list[DocumentWithSegments]]:
        """Return the documents that a tenant has stored under a URI, oldest first.

        A segment's URI finds the document that the segment belongs to. A file URI
        also finds what is stored under its canonical spelling, and that comes first.
        If nothing is stored under the URI of a part, what it is a part of is looked
        up. The address where the documents were found comes with them.

        Raises:
            ValueError: The URI is missing, nothing is stored under it, or there is
                no such tenant.
        """
        if not uri:
            raise ValueError("The uri argument is required")
        storage = self.tenant_manager.get_adapter(tenant_id)
        find = storage.find_root_documents
        canonical, *enclosing = enclosing_uris(uri)
        found = {uri: [*find(canonical), *find(uri)]}
        found.update((address, find(address)) for address in enclosing)
        for address, doc_ids in found.items():
            if doc_ids:
                return address, [
                    storage.get_document_with_segments(doc_id)
                    for doc_id in dict.fromkeys(doc_ids)
                ]
        raise ValueError(
            f"Nothing has been ingested under {uri} in the tenant {tenant_id!r}"
        )

    async def _read(self, uri: str, documents: list[DocumentWithSegments]) -> list[str]:
        """Return the full text of everything stored under a URI.

        What was retracted is left out while anything else is stored there.

        Raises:
            ValueError: All that is left is a source that can't be read any more.
        """
        kept = [
            document for document in documents if not document["parent"]["tombstoned"]
        ] or documents
        answers: list[str] = []
        failures: list[ValueError] = []
        for stored in _by_address(uri, documents):
            records: list[DocumentWithSegments] = []
            for document in stored:
                if document not in kept:
                    continue
                segment_texts = _segment_texts(uri, document)
                answers += segment_texts
                if not segment_texts:
                    records.append(document)

            pointers = self._find_pointers(records, stored)
            try:
                text = await _read_source_text(pointers, records, stored)
            except ValueError as gone:
                failures.append(gone)
                text = str(gone)
            if text is not None:
                answers.append(text)
                records = [record for record in records if record not in pointers]
            answers += [_read_record(record) for record in records]
        if len(answers) == len(failures):
            raise failures[0]
        return list(dict.fromkeys(answers))

    def _find_pointers(
        self, records: list[DocumentWithSegments], stored: list[DocumentWithSegments]
    ) -> list[DocumentWithSegments]:
        """Return the records that only point to the text they were ingested from.

        A plugin that keeps a text of its own under the address doesn't need the
        source, even if that text was retracted.
        """
        keepers = {
            document["parent"]["plugin"]
            for document in stored
            if self._was_ingested(document["parent"])
            and _own_text(document["parent"]) is not None
        }
        return [
            record
            for record in records
            if self._was_ingested(record["parent"])
            and record["parent"]["plugin"] not in keepers
        ]

    def _was_ingested(self, parent: ParentDocument) -> bool:
        """Whether a plugin stored the document from what its URI stands for.

        Only an ``IngestProcessor`` does. A record type that callers can submit
        never counts, because its URI is whatever the caller chose.
        """
        return any(
            record_type.name == parent["record_type"] and not record_type.submittable
            for processor in self.registry.get_ingest_processors()
            if processor.name == parent["plugin"]
            for record_type in processor.record_types
        )


def _pick_segments(documents: list[DocumentWithSegments]) -> JsonObject:
    """Return the oldest document that has segments, or else the oldest one."""
    document = next((each for each in documents if each["segments"]), documents[0])
    [parent, *segments] = without_full_text([document["parent"], *document["segments"]])
    return {"parent": parent, "segments": segments}


def _is_live(uri: str) -> bool:
    """Whether a URI leads to a whole document that can be read again."""
    try:
        address = urllib.parse.urlparse(uri)
    except ValueError:
        return False  # An identity key that isn't a well-formed address.
    if address.scheme == "file" and address.fragment:
        return False  # A part of a file, not a file that was ingested.
    return address.scheme in _LIVE_SCHEMES


def _by_address(
    uri: str, documents: list[DocumentWithSegments]
) -> list[list[DocumentWithSegments]]:
    """Group documents by their address, with what is stored at the URI first.

    A document at another address is there because one of its segments has the URI.
    """
    groups: dict[str, list[DocumentWithSegments]] = {}
    for document in documents:
        address = canonical_uri(document["parent"]["uri"])
        groups.setdefault(address, []).append(document)
    asked = canonical_uri(uri)
    first = groups.pop(asked, None)
    return [first, *groups.values()] if first else [*groups.values()]


async def _read_source_text(
    pointers: list[DocumentWithSegments],
    records: list[DocumentWithSegments],
    stored: list[DocumentWithSegments],
) -> str | None:
    """Return the text that documents at one address were ingested from, or None.

    Args:
        pointers: The documents that need the text, because they keep none.
        records: The documents that are read.
        stored: All documents at the address, retracted ones included, because one
            of those can hold the text that was sent in for the others.

    Raises:
        ValueError: The live source can no longer be read.
    """
    for document in stored:
        sent = document["parent"]["metadata"].get(SENT_TEXT)
        if isinstance(sent, str) and (pointers or document in records):
            return sent
    if pointers and _is_live(pointers[0]["parent"]["uri"]):
        return await _read_live(pointers[0]["parent"]["uri"])
    return None


def _read_record(document: DocumentWithSegments) -> str:
    """Return the text that a record keeps, or else all of it, as JSON."""
    parent = document["parent"]
    text = _own_text(parent)
    if text is not None:
        return text
    # A text that was sent in is answered by itself.
    metadata = {
        key: value for key, value in parent["metadata"].items() if key != SENT_TEXT
    }
    return json.dumps({**document, "parent": {**parent, "metadata": metadata}})


def _segment_texts(uri: str, document: DocumentWithSegments) -> list[str]:
    """Return the texts that a document's segments keep under a URI.

    A segment with its document's own URI holds a part of what the URI names, so
    it doesn't count.
    """
    asked = canonical_uri(uri)
    if canonical_uri(document["parent"]["uri"]) == asked:
        return []
    texts = [
        _own_text(segment)
        for segment in document["segments"]
        if canonical_uri(segment["uri"]) == asked
    ]
    return [text for text in texts if text is not None]


def _own_text(record: ParentDocument | Segment) -> str | None:
    """Return the whole text that a plugin keeps in a record, or None."""
    text = record["metadata"].get("local_payload")
    return text if isinstance(text, str) else None


def without_full_text(records: Sequence[Mapping[str, Any]]) -> list[JsonObject]:
    """Leave out the whole texts that some records keep with them.

    A list shows what was found. ``get_full_document`` returns a whole text.
    """
    return [
        {
            **record,
            "metadata": {
                key: value
                for key, value in record["metadata"].items()
                if key not in _FULL_TEXT_KEYS
            },
        }
        for record in records
    ]


async def _read_live(uri: str) -> str:
    """Read a document from the source it was ingested from.

    Raises:
        ValueError: The source can no longer be read.
    """
    try:
        return await read_source(uri)
    except Exception as error:
        # The gateway turns a ValueError into an MCP error reply.
        raise ValueError(
            f"Document no longer available at {uri}. Details: {error}"
        ) from error
