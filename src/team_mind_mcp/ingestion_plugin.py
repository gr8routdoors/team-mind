import json
from dataclasses import dataclass, field

from mcp.types import Tool, TextContent
from team_mind_mcp.file_uris import canonical_uri
from team_mind_mcp.server import ToolProvider, PluginRegistry
from team_mind_mcp.ingestion import IngestionBundle, IngestionPipeline
from team_mind_mcp.media_types import normalize_media_type


@dataclass
class _RequestedItems:
    """The items of one ``ingest_documents`` call, sorted out for the pipeline."""

    uris: list[str]
    contents: dict[str, str] = field(default_factory=dict)
    declared_media_types: dict[str, str] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)

    def reject(self, uri: str, reason: str) -> None:
        """Leave a URI out of the ingestion, whatever was asked of it so far."""
        self.uris = [kept for kept in self.uris if kept != uri]
        self.contents.pop(uri, None)
        self.declared_media_types.pop(uri, None)
        self.rejected[uri] = reason


def _describe_outcome(bundle: IngestionBundle) -> list[str]:
    """Say how many items went to a processor, and which found none."""
    skipped = bundle.unprocessed_inline_uris
    queued = len(bundle.uris) - len(skipped)
    messages = []
    if queued:
        messages.append(f"Successfully queued {queued} items for ingestion.")
    if skipped:
        listed = ", ".join(
            f"{uri} ({bundle.declared_media_types[uri]})" for uri in skipped
        )
        messages.append(f"Not stored: no enabled processor accepts {listed}.")
    return messages


class IngestionPlugin(ToolProvider):
    """Exposes the internal ingestion loop to external MCP Clients."""

    def __init__(self, registry: PluginRegistry, storage=None, tenant_manager=None):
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
                description="Ingest new documents or URIs into the central knowledge base. Requires at least one item in 'uris' or 'documents'.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "uris": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "List of URIs to ingest by reference (e.g., "
                                "file:///path/to/docs, https://example.com/api.md). "
                                "In a file name, write # as %23, ? as %3F and % as "
                                "%25."
                            ),
                        },
                        "documents": {
                            "type": "array",
                            "description": "Documents to ingest by value. Each item's 'uri' is the identity key; supply 'content' to pass raw content inline (no fetch), in which case 'media_type' is required. Omit 'content' to ingest the uri by reference.",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "uri": {
                                        "type": "string",
                                        "description": "Identity key for idempotency / updates.",
                                    },
                                    "content": {
                                        "type": "string",
                                        "description": "Optional inline raw content; when present it is used directly with no fetch.",
                                    },
                                    "media_type": {
                                        "type": "string",
                                        "description": "Media type of the content (e.g. text/markdown). Required when 'content' is present.",
                                    },
                                },
                                "required": ["uri"],
                            },
                        },
                        "semantic_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Semantic types for routing this ingest to matching processors.",
                        },
                        "reliability_hint": {
                            "type": "number",
                            "description": "Optional reliability hint (0.0–1.0) for the ingested content.",
                        },
                        "tenant_id": {
                            "type": "string",
                            "description": "Tenant to ingest documents into (default: 'default').",
                        },
                    },
                    # "uris or documents" is checked in the handler: several
                    # model APIs reject a tool whose schema has a top-level
                    # anyOf, which would take every other tool down with it.
                },
            ),
            Tool(
                name="submit_structured",
                description="Submit one or more pre-refined records for validated ingestion against their record types' JSON Schemas.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "records": {
                            "type": "array",
                            "description": "Batch of records; each validated and written independently.",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "record_type": {
                                        "type": "string",
                                        "description": "The refined record type (routing key).",
                                    },
                                    "payload": {
                                        "type": "object",
                                        "description": "The record as JSON; validated against the record type's schema. Stored 1:1 as the metadata sub-document.",
                                    },
                                    "uri": {
                                        "type": "string",
                                        "description": "Identity key for idempotency / updates.",
                                    },
                                    "reliability_hint": {
                                        "type": "number",
                                        "description": "Optional confidence seed (0.0–1.0); top rung of SPEC-007 reliability seeding.",
                                    },
                                },
                                "required": ["record_type", "payload", "uri"],
                            },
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

    async def call_tool(self, name: str, arguments: dict) -> list[TextContent]:
        if name == "ingest_documents":
            return await self._call_ingest_documents(arguments)
        if name == "submit_structured":
            return await self._call_submit_structured(arguments)
        raise ValueError(f"Unsupported tool: {name}")

    @staticmethod
    def _normalize_documents(uris: list[str], documents: list[dict]) -> _RequestedItems:
        """Fold ``uris`` (by-reference) and ``documents`` (by-value) into one form.

        An item that cannot be used is rejected by itself. That is one that
        supplies ``content`` but no ``media_type`` (SPEC-012 STORY-006 AC-002), or
        one ``uri`` given two different sources (two contents, or a content and
        a reference). The uri is the identity key, so only one of them could be
        kept, and the caller has to say which.
        """
        items = _RequestedItems(uris=[canonical_uri(uri) for uri in uris])

        for item in documents:
            uri = item.get("uri")
            if not uri:
                items.rejected["a document with an empty uri"] = "it needs one"
                continue
            uri = canonical_uri(uri)
            content = item.get("content")
            media_type = normalize_media_type(item.get("media_type") or "")
            if content is not None and not media_type:
                items.reject(uri, "media_type is required with inline content")
            elif uri in items.uris and items.contents.get(uri) != content:
                items.reject(
                    uri,
                    "it is listed more than once with different sources; "
                    "give one content or one reference",
                )
            elif uri not in items.rejected:
                items.uris.append(uri)
                if content is not None:
                    items.contents[uri] = content
                if media_type:
                    items.declared_media_types[uri] = media_type

        return items

    async def _call_ingest_documents(self, arguments: dict) -> list[TextContent]:
        uris = arguments.get("uris") or []
        documents = arguments.get("documents") or []
        if not uris and not documents:
            raise ValueError(
                "At least one URI or document is required for ingest_documents"
            )

        semantic_types = arguments.get("semantic_types")
        reliability_hint = arguments.get("reliability_hint")
        tenant_id = arguments.get("tenant_id", "default")

        items = self._normalize_documents(uris, documents)
        bundle, error = None, ""
        try:
            bundle = await self.pipeline.ingest(
                items.uris,
                semantic_types=semantic_types,
                reliability_hint=reliability_hint,
                tenant_id=tenant_id,
                contents=items.contents,
                declared_media_types=items.declared_media_types,
            )
        except Exception as e:
            error = f" Error: {e}"

        if bundle is None:
            messages = [f"Failed to queue any items or no valid URIs found.{error}"]
        else:
            messages = _describe_outcome(bundle)
        failures = items.rejected | (bundle.failures if bundle else {})
        if failures:
            reasons = "; ".join(f"{uri} ({why})" for uri, why in failures.items())
            messages.append(f"Not stored: {reasons}.")
        return [TextContent(type="text", text=" ".join(messages))]

    async def _call_submit_structured(self, arguments: dict) -> list[TextContent]:
        records = arguments.get("records", [])
        tenant_id = arguments.get("tenant_id", "default")

        try:
            # Empty batch is rejected inside the pipeline (at least one record
            # required); a per-record error stays inside the results list.
            results = await self.pipeline.ingest_structured(
                records, tenant_id=tenant_id
            )
        except Exception as e:
            return [
                TextContent(
                    type="text",
                    text=f"submit_structured failed: {str(e)}",
                )
            ]

        return [TextContent(type="text", text=json.dumps(results))]
