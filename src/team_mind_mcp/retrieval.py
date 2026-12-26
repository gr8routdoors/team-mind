import json
import urllib.parse

from mcp.types import Tool, TextContent
from team_mind_mcp.embedding import mock_embed
from team_mind_mcp.file_uris import canonical_uri
from team_mind_mcp.server import PluginRegistry, ToolProvider
from team_mind_mcp.sources import read_source
from team_mind_mcp.storage import SENT_TEXT, StorageAdapter


_LIVE_SCHEMES = ("file", "http", "https")

# The metadata that holds a whole text.
_FULL_TEXT_KEYS = (SENT_TEXT, "local_payload")


class DocumentRetrievalPlugin(ToolProvider):
    """Reads back documents that Team Mind has stored.

    Only a URI that names a stored document can be read. A document that was
    ingested by reference is read live from its source. Content that was sent in
    is answered from the stored copy, whatever its URI looks like.

    Args:
        storage: The adapter to read from.
        registry: Tells which record types are read from a source rather than
            sent in by callers.
    """

    def __init__(self, storage: StorageAdapter, registry: PluginRegistry):
        self.storage = storage
        self.registry = registry

    @property
    def name(self) -> str:
        return "retrieval_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="retrieve_documents",
                description=(
                    "Search stored documents. Use 'vector' mode for semantic similarity "
                    "(requires query_text), or 'weight' mode for recency/usage ranked "
                    "retrieval (no query_text needed)."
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
                                "query_text), 'weight' for recency/usage ranked retrieval "
                                "(no query_text needed)."
                            ),
                        },
                        "metadata_filters": {
                            "type": "object",
                            "description": "Filter results by metadata key-value pairs (AND semantics).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum number of results (default 10).",
                        },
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
                        }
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
                        }
                    },
                    "required": ["uri"],
                },
            ),
        ]

    async def _retrieve_documents(self, arguments: dict) -> list[TextContent]:
        """Handle the retrieve_documents tool call."""
        query_mode = arguments.get("query_mode", "vector")
        query_text = arguments.get("query_text")
        limit = int(arguments.get("limit", 5))
        metadata_filters = arguments.get("metadata_filters") or None

        if query_mode == "weight":
            results = self.storage.retrieve_by_weight(
                limit=limit,
                metadata_filters=metadata_filters,
            )
        else:
            # vector mode (default)
            if not query_text:
                raise ValueError("query_text is required for vector mode")
            vector = mock_embed(query_text)
            results = self.storage.retrieve_by_vector_similarity(
                vector,
                limit=limit,
                metadata_filters=metadata_filters,
            )

        listed = without_full_text(results)
        return [TextContent(type="text", text=json.dumps(listed))]

    async def call_tool(self, name: str, arguments: dict) -> list[TextContent]:
        if name == "retrieve_documents":
            return await self._retrieve_documents(arguments)
        if name == "get_document_segments":
            document = self._get_segments(arguments.get("uri"))
            return [TextContent(type="text", text=json.dumps(document))]
        if name != "get_full_document":
            raise ValueError(f"Unsupported tool: {name}")

        uri = arguments.get("uri")
        documents = self._find_stored(uri)
        texts = await self._read(uri, documents)
        return [TextContent(type="text", text=text) for text in texts]

    def _get_segments(self, uri: str | None) -> dict:
        """Return the document stored under a URI, with its segments.

        When several documents share the URI, the oldest one that has segments
        is returned.
        """
        documents = self._find_stored(uri)
        document = next((d for d in documents if d["segments"]), documents[0])
        [parent, *segments] = without_full_text(
            [document["parent"], *document["segments"]]
        )
        return {"parent": parent, "segments": segments}

    def _find_stored(self, uri: str | None) -> list[dict]:
        """Return the documents stored under a URI, oldest first.

        A segment's URI finds the document that the segment belongs to. A file URI
        also finds what is stored under its canonical spelling, and that comes first.
        Each has the shape of ``StorageAdapter.get_document_with_segments``.

        Raises:
            ValueError: The URI is missing, or nothing is stored under it.
        """
        if not uri:
            raise ValueError("The uri argument is required")
        find = self.storage.find_root_documents
        documents = [
            self.storage.get_document_with_segments(doc_id)
            for doc_id in dict.fromkeys([*find(canonical_uri(uri)), *find(uri)])
        ]
        if not documents:
            raise ValueError(
                f"Nothing has been ingested under {uri} in the default tenant"
            )
        return documents

    async def _read(self, uri: str, documents: list[dict]) -> list[str]:
        """Return the full text of everything stored under a URI.

        What plugins ingested from one address is one document, however many of
        them stored it, and its text comes first. Each other record is answered by
        itself. One that was retracted is left out while anything else is there.

        Raises:
            ValueError: All that is left is a source that can't be read any more.
        """
        answers, failures = [], []
        for stored in _by_address(uri, documents):
            records = [d for d in stored if not d["parent"]["tombstoned"]] or stored
            try:
                text = await self._read_text(uri, stored)
            except ValueError as gone:
                failures.append(gone)
                text = str(gone)
            if text is not None:
                answers.append(text)
                records = [d for d in records if not self._was_ingested(d["parent"])]
            answers += [_read_record(uri, record) for record in records]
        if len(answers) == len(failures):
            raise failures[0]
        return list(dict.fromkeys(answers))

    async def _read_text(self, uri: str, documents: list[dict]) -> str | None:
        """Return the text that plugins ingested from one address, or None.

        A stored copy comes first, then the live source. The copy of a text that was
        sent in counts whichever record keeps it.

        Raises:
            ValueError: The source can no longer be read.
        """
        ingested = [d["parent"] for d in documents if self._was_ingested(d["parent"])]
        texts = (
            _segment_texts(uri, documents)
            + _texts([document["parent"] for document in documents], SENT_TEXT)
            + _texts(ingested, "local_payload")
        )
        if texts:
            return texts[0]
        if ingested and _is_live(ingested[0]["uri"]):
            return await _read_live(ingested[0]["uri"])
        return None

    def _was_ingested(self, parent: dict) -> bool:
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


def _is_live(uri: str) -> bool:
    """Whether a URI leads to a whole document that can be read again."""
    try:
        address = urllib.parse.urlparse(uri)
    except ValueError:
        return False  # An identity key that isn't a well-formed address.
    if address.scheme == "file" and address.fragment:
        return False  # A part of a file, not a file that was ingested.
    return address.scheme in _LIVE_SCHEMES


def _by_address(uri: str, documents: list[dict]) -> list[list[dict]]:
    """Group documents by their address, with what is stored at the URI first.

    A document at another address is there because one of its segments has the URI.
    """
    groups: dict[str, list[dict]] = {}
    for document in documents:
        address = canonical_uri(document["parent"]["uri"])
        groups.setdefault(address, []).append(document)
    asked = canonical_uri(uri)
    return [groups[address] for address in sorted(groups, key=lambda a: a != asked)]


def _read_record(uri: str, record: dict) -> str:
    """Return the full text that a record keeps, or else all of it, as JSON."""
    parent = record["parent"]
    texts = _segment_texts(uri, [record]) + _texts([parent], "local_payload")
    if texts:
        return texts[0]
    # A text that was sent in is answered by itself.
    metadata = {k: v for k, v in parent["metadata"].items() if k != SENT_TEXT}
    return json.dumps({**record, "parent": {**parent, "metadata": metadata}})


def _segment_texts(uri: str, documents: list[dict]) -> list[str]:
    """Return the whole texts that segments stored under a URI keep.

    A segment with its document's own URI holds a part of what the URI names, so
    it doesn't count.
    """
    asked = canonical_uri(uri)
    segments = [
        segment
        for document in documents
        if canonical_uri(document["parent"]["uri"]) != asked
        for segment in document["segments"]
        if canonical_uri(segment["uri"]) == asked
    ]
    return _texts(segments, "local_payload")


def _texts(records: list[dict], key: str) -> list[str]:
    """Return the whole texts that records keep under a metadata key."""
    texts = [record["metadata"].get(key) for record in records]
    return [text for text in texts if isinstance(text, str)]


def without_full_text(records: list[dict]) -> list[dict]:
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
    except Exception as e:
        # The gateway turns a ValueError into an MCP error reply.
        raise ValueError(f"Document no longer available at {uri}. Details: {e}") from e
