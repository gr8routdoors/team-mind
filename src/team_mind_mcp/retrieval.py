import json
import urllib.request
import urllib.parse
from pathlib import Path
from mcp.types import Tool, TextContent
from team_mind_mcp.embedding import mock_embed
from team_mind_mcp.server import ToolProvider
from team_mind_mcp.storage import StorageAdapter


class DocumentRetrievalPlugin(ToolProvider):
    """Fetches full document text from local DB or live URI pointer."""

    def __init__(self, storage: StorageAdapter):
        self.storage = storage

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
                description="Retrieve the complete text content of a document by its URI.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "uri": {"type": "string", "description": "The URI pointer"}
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

        return [TextContent(type="text", text=json.dumps(results))]

    async def call_tool(self, name: str, arguments: dict) -> list[TextContent]:
        if name == "retrieve_documents":
            return await self._retrieve_documents(arguments)
        if name == "get_document_segments":
            document = self._get_segments(arguments["uri"])
            return [TextContent(type="text", text=json.dumps(document))]
        if name != "get_full_document":
            raise ValueError(f"Unsupported tool: {name}")

        uri = arguments.get("uri")
        if not uri:
            raise ValueError("URI is required for get_full_document")

        # 1. Fetch from Local DB if stored
        if self.storage._conn:
            with self.storage._conn:
                cursor = self.storage._conn.execute(
                    "SELECT metadata, id FROM documents WHERE uri = ?", (uri,)
                )
                row = cursor.fetchone()
                if row:
                    meta = json.loads(row[0]) if row[0] else {}
                    if "local_payload" in meta:
                        return [TextContent(type="text", text=meta["local_payload"])]
                    # A pushed record or inline document may live under a URI
                    # that is only an identity key (``mem://``, ``service://``).
                    # There is nothing to fetch, so return what is stored.
                    scheme = urllib.parse.urlparse(uri).scheme
                    if scheme not in ("file", "http", "https"):
                        stored = self.storage.get_document_with_segments(row[1])
                        return [TextContent(type="text", text=json.dumps(stored))]

        # 2. Fallback to live URI retrieval
        try:
            if uri.startswith("file://"):
                path_str = urllib.parse.urlparse(uri).path
                path = Path(path_str)
                if not path.exists():
                    raise FileNotFoundError(f"File not found: {path}")
                content = path.read_text(encoding="utf-8")
            else:
                req = urllib.request.urlopen(uri)
                content = req.read().decode("utf-8")
            return [TextContent(type="text", text=content)]
        except Exception as e:
            # Throwing a ValueError here forces the MCP Gateway to return an MCP Error Schema
            raise ValueError(f"Document no longer available at {uri}. Details: {e}")

    def _get_segments(self, uri: str) -> dict:
        """Return the document stored under a URI, with its segments.

        When several documents share the URI, the oldest one that has segments
        is returned.
        """
        documents = [
            self.storage.get_document_with_segments(doc_id)
            for doc_id in self.storage.find_root_documents(uri)
        ]
        if not documents:
            raise ValueError(f"Nothing has been ingested under {uri}")
        return next((d for d in documents if d["segments"]), documents[0])
