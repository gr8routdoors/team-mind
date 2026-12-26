import json
import urllib.request
import urllib.parse

from mcp.types import Tool, TextContent
from team_mind_mcp.embedding import mock_embed
from team_mind_mcp.file_uris import canonical_uri, path_from_uri
from team_mind_mcp.server import PluginRegistry, ToolProvider
from team_mind_mcp.storage import SENT_TEXT, StorageAdapter


_LIVE_SCHEMES = ("file", "http", "https")

# The metadata that holds a whole text, in the order to look for one.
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
                    "Retrieve the complete text content of an ingested document "
                    "by its URI."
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
        return [TextContent(type="text", text=self._read(uri, documents))]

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

        Each has the shape of ``StorageAdapter.get_document_with_segments``. A
        segment's URI finds the document that the segment belongs to. A file
        URI is found however its path is spelled.

        Raises:
            ValueError: The URI is missing, or nothing is stored under it.
        """
        if not uri:
            raise ValueError("The uri argument is required")
        find = self.storage.find_root_documents
        documents = [
            self.storage.get_document_with_segments(doc_id)
            for doc_id in find(canonical_uri(uri)) or find(uri)
        ]
        if not documents:
            raise ValueError(
                f"Nothing has been ingested under {uri} in the default tenant"
            )
        return documents

    def _read(self, uri: str, documents: list[dict]) -> str:
        """Return the full text of what is stored under a URI.

        A stored copy comes first, then the live source. A record that has
        neither is returned whole, as JSON. A segment without a text of its own
        is answered by the document that it belongs to.
        """
        parents = [document["parent"] for document in documents]
        segments = [
            segment
            for document in documents
            for segment in document["segments"]
            if segment["uri"] in (uri, canonical_uri(uri))
        ]
        texts = _full_texts(segments) + _full_texts(parents)
        if texts:
            return texts[0]
        for parent in parents:
            if self._has_live_source(parent):
                return _read_live(parent["uri"])
        return json.dumps(documents[0])

    def _has_live_source(self, parent: dict) -> bool:
        """Whether the document's URI says where its plugin read it from.

        Only an ``IngestProcessor`` reads from URIs. A record type that callers
        can submit never counts, because its URI is whatever the caller chose.
        """
        try:
            address = urllib.parse.urlparse(parent["uri"])
        except ValueError:
            return False  # An identity key that isn't a well-formed address.
        if address.scheme not in _LIVE_SCHEMES:
            return False
        if address.scheme == "file" and address.fragment:
            return False  # A part of a file, not a file that was ingested.
        return any(
            record_type.name == parent["record_type"] and not record_type.submittable
            for processor in self.registry.get_ingest_processors()
            if processor.name == parent["plugin"]
            for record_type in processor.record_types
        )


def _full_texts(records: list[dict]) -> list[str]:
    """Return the whole texts that records keep, sent-in ones first."""
    texts = [
        record["metadata"].get(key) for key in _FULL_TEXT_KEYS for record in records
    ]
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


def _read_live(uri: str) -> str:
    """Read a document from the source it was ingested from.

    Raises:
        ValueError: The source can no longer be read.
    """
    try:
        if uri.startswith("file://"):
            path = path_from_uri(uri)
            if not path.exists():
                raise FileNotFoundError(f"File not found: {path}")
            return path.read_text(encoding="utf-8")
        with urllib.request.urlopen(uri) as response:
            return response.read().decode("utf-8")
    except Exception as e:
        # The gateway turns a ValueError into an MCP error reply.
        raise ValueError(f"Document no longer available at {uri}. Details: {e}") from e
