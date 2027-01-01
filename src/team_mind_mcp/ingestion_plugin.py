"""The tools that take documents and finished records in."""

import json
from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from typing import Any, ClassVar

from mcp.types import TextContent, Tool

from team_mind_mcp.file_uris import canonical_uri, source_uri
from team_mind_mcp.ingestion import RECORD_SCHEMA, IngestionPipeline
from team_mind_mcp.ingestion_report import describe_ingestion
from team_mind_mcp.json_types import JsonObject, JsonSchema
from team_mind_mcp.media_types import normalize_media_type
from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.reliability import reliability_schema
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.toolkit import validate_record

_DOCUMENT_SCHEMA: JsonSchema = {
    "type": "object",
    "properties": {
        "uri": {
            "type": "string",
            "description": "Identity key for idempotency / updates.",
        },
        "content": {
            "type": "string",
            "description": (
                "Optional inline raw content; when present it is used directly with no "
                "fetch."
            ),
        },
        "media_type": {
            "type": "string",
            "description": (
                "Media type of the content (e.g. text/markdown). Required when "
                "'content' is present."
            ),
        },
    },
    "required": ["uri"],
    "additionalProperties": False,
}


@dataclass
class _RequestedItems:
    """The items of one ``ingest_documents`` call, sorted out for the pipeline.

    An item that can't be used is rejected by itself, with a reason.
    """

    uris: list[str] = field(default_factory=list[str])
    contents: dict[str, str] = field(default_factory=dict[str, str])
    declared_media_types: dict[str, str] = field(default_factory=dict[str, str])
    rejected: dict[str, str] = field(default_factory=dict[str, str])

    def add_uri(self, number: int, uri: Any) -> None:
        """Add an item of ``uris``, whose text is to be read from its address."""
        if isinstance(uri, str) and uri:
            self.uris.append(source_uri(uri))
        else:
            reason = "it has to be a string that isn't empty"
            self.rejected[f"item {number} of uris"] = reason

    def add_document(self, number: int, document: Any) -> None:
        """Add an item of ``documents``, which may come with its text.

        A text needs a media type (SPEC-012 STORY-006 AC-002). Only one text can be
        kept under a URI, so if several are given, or a text and a reference, the
        caller has to say which one counts.
        """
        errors = validate_record(document, _DOCUMENT_SCHEMA)
        if not errors and not document["uri"]:
            errors = ["it has an empty uri"]
        if errors:
            self.rejected[f"item {number} of documents"] = "; ".join(errors)
            return

        content: str | None = document.get("content")
        media_type = normalize_media_type(document.get("media_type") or "")
        address_of = source_uri if content is None else canonical_uri
        uri = address_of(document["uri"])
        if content is not None and not media_type:
            self._reject(uri, "media_type is required with inline content")
        elif uri in self.uris and self.contents.get(uri) != content:
            self._reject(
                uri,
                "it is listed more than once with different sources; "
                "give one content or one reference",
            )
        elif uri not in self.rejected:
            self.uris.append(uri)
            if content is not None:
                self.contents[uri] = content
            if media_type:
                self.declared_media_types[uri] = media_type

    def _reject(self, uri: str, reason: str) -> None:
        """Leave a URI out of the ingestion, whatever was asked of it so far."""
        self.uris = [kept for kept in self.uris if kept != uri]
        self.contents.pop(uri, None)
        self.declared_media_types.pop(uri, None)
        self.rejected[uri] = reason


class IngestionPlugin(ToolProvider):
    """Lets MCP clients add documents and finished records."""

    lists_judged_by_item: ClassVar[Mapping[str, Set[str]]] = {
        "ingest_documents": {"uris", "documents"},
        "submit_structured": {"records"},
    }

    def __init__(
        self,
        registry: PluginRegistry,
        storage: StorageAdapter | None = None,
        tenant_manager: TenantStorageManager | None = None,
    ):
        self.registry = registry
        self.pipeline = IngestionPipeline(
            self.registry, storage=storage, tenant_manager=tenant_manager
        )

    @property
    def name(self) -> str:
        return "ingestion_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="ingest_documents",
                description=(
                    "Ingest new documents or URIs into the central knowledge base. "
                    "Requires at least one item in 'uris' or 'documents'."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "uris": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "List of URIs to ingest by reference (e.g., "
                                "file:///path/to/docs, https://example.com/api.md). "
                                "A web address needs a file extension that a plugin "
                                "takes, and its links are not followed. "
                                "In a file name, write # as %23, ? as %3F and % as "
                                "%25."
                            ),
                        },
                        "documents": {
                            "type": "array",
                            "description": (
                                "Documents to ingest by value. Each item's 'uri' is "
                                "the identity key; supply 'content' to pass raw "
                                "content inline (no fetch), in which case 'media_type' "
                                "is required. Omit 'content' to ingest the uri by "
                                "reference."
                            ),
                            "items": _DOCUMENT_SCHEMA,
                        },
                        "semantic_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Semantic types for routing this ingest to matching "
                                "processors."
                            ),
                        },
                        "reliability_hint": reliability_schema(
                            "Optional reliability hint (0.0–1.0) for the ingested "
                            "content."
                        ),
                        "tenant_id": {
                            "type": "string",
                            "description": (
                                "Tenant to ingest documents into (default: 'default')."
                            ),
                        },
                    },
                    # "uris or documents" is checked in the handler: several
                    # model APIs reject a tool whose schema has a top-level
                    # anyOf, which would take every other tool down with it.
                },
            ),
            Tool(
                name="submit_structured",
                description=(
                    "Submit one or more pre-refined records for validated ingestion "
                    "against their record types' JSON Schemas."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "records": {
                            "type": "array",
                            "description": (
                                "Batch of records; each validated and written "
                                "independently."
                            ),
                            "items": RECORD_SCHEMA,
                        },
                        "tenant_id": {
                            "type": "string",
                            "description": "Tenant for the batch (default: 'default').",
                        },
                    },
                    "required": ["records"],
                },
            ),
        ]

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        if name == "ingest_documents":
            return await self._call_ingest_documents(arguments)
        if name == "submit_structured":
            return await self._call_submit_structured(arguments)
        raise ValueError(f"Unsupported tool: {name}")

    async def _call_ingest_documents(self, arguments: JsonObject) -> list[TextContent]:
        uris: list[Any] = arguments.get("uris") or []
        documents: list[Any] = arguments.get("documents") or []
        if not uris and not documents:
            raise ValueError(
                "At least one URI or document is required for ingest_documents"
            )
        items = _RequestedItems()
        for number, uri in enumerate(uris, start=1):
            items.add_uri(number, uri)
        for number, document in enumerate(documents, start=1):
            items.add_document(number, document)

        try:
            bundle = await self.pipeline.ingest(
                items.uris,
                semantic_types=arguments.get("semantic_types"),
                reliability_hint=arguments.get("reliability_hint"),
                tenant_id=arguments.get("tenant_id", "default"),
                contents=items.contents,
                declared_media_types=items.declared_media_types,
            )
        except Exception as error:
            text = f"{describe_ingestion(None, items.rejected)} Error: {error}"
        else:
            text = describe_ingestion(bundle, items.rejected)
        return [TextContent(type="text", text=text)]

    async def _call_submit_structured(self, arguments: JsonObject) -> list[TextContent]:
        try:
            results = await self.pipeline.ingest_structured(
                arguments.get("records", []),
                tenant_id=arguments.get("tenant_id", "default"),
            )
        except Exception as error:
            text = f"submit_structured failed: {error}"
        else:
            text = json.dumps(results)
        return [TextContent(type="text", text=text)]
