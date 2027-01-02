"""The built-in plugin that stores Markdown by paragraph, and searches all records."""

import json
import re
from functools import partial

from mcp.types import TextContent, Tool

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionEvent,
    IngestProcessor,
    RecordTypeSpec,
    ToolProvider,
)
from team_mind_mcp.search import (
    METADATA_FILTERS_OPTION,
    TENANT_IDS_OPTION,
    search_tenants,
)
from team_mind_mcp.source_records import ParsedSegment, ParsedSource, store_sources
from team_mind_mcp.sources import read_source
from team_mind_mcp.storage import SearchFilters
from team_mind_mcp.tenant_manager import TenantStorageManager

# How many records semantic_search returns when the caller doesn't say.
_DEFAULT_LIMIT = 5


def _paragraphs(content: str) -> list[str]:
    """Split a text at its blank lines, which may hold spaces or a carriage return."""
    pieces = re.split(r"\n\s*\n", content)
    return [piece.strip() for piece in pieces if piece.strip()]


def _parse(uri: str, text: str) -> ParsedSource:
    chunks = _paragraphs(text)
    return ParsedSource(
        payload={"source_uri": uri, "chunk_count": len(chunks)},
        segments=[
            ParsedSegment(
                uri=f"{uri}#chunk-{number}",
                record_type="markdown_chunk",
                payload={"chunk": chunk},
            )
            for number, chunk in enumerate(chunks)
        ],
    )


class MarkdownPlugin(ToolProvider, IngestProcessor):
    """Parses markdown resources, generates embeddings, and exposes semantic search."""

    def __init__(self, tenant_manager: TenantStorageManager):
        self.tenant_manager = tenant_manager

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
        """Store each text as a document, with a segment for each of its paragraphs."""
        stored = await store_sources(
            bundle,
            self,
            document_type="markdown_source",
            read=partial(read_source, accept_html=False),
            parse=_parse,
        )
        return stored.events()
