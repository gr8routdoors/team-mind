"""The tools that rate or hide a record, and list the ratings with their reasons."""

import json

from mcp.types import TextContent, Tool

from team_mind_mcp.file_uris import enclosing_uris
from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.storage import FeedbackLogEntry
from team_mind_mcp.tenant_manager import TenantStorageManager

# How many entries list_feedback returns when the caller doesn't say.
_DEFAULT_LIMIT = 50


class FeedbackPlugin(ToolProvider):
    """Lets AI agents and humans rate records, and read back why they were rated."""

    def __init__(self, tenant_manager: TenantStorageManager):
        self.tenant_manager = tenant_manager

    @property
    def name(self) -> str:
        return "feedback_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="provide_feedback",
                description=(
                    "Provide relevance feedback on a document to influence future "
                    "search rankings."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "doc_id": {
                            "type": "integer",
                            "description": "The document ID to provide feedback on.",
                        },
                        "signal": {
                            "type": "integer",
                            "description": (
                                "Feedback signal from -5 (strongly demote) to +5 "
                                "(strongly promote). With tombstone, 0 leaves the "
                                "score as it is. On its own, 0 is a neutral rating."
                            ),
                        },
                        "reason": {
                            "type": "string",
                            "description": (
                                "Optional reason for the feedback. It is kept with "
                                "the rating, and list_feedback returns it."
                            ),
                        },
                        "tombstone": {
                            "type": "boolean",
                            "description": (
                                "If true, mark document as tombstoned (excluded from "
                                "results). If false, un-tombstone."
                            ),
                        },
                        "tenant_id": {
                            "type": "string",
                            "description": (
                                "Tenant that owns the document: the tenant_id of "
                                "the search result."
                            ),
                        },
                    },
                    "required": ["doc_id", "signal", "tenant_id"],
                },
            ),
            Tool(
                name="list_feedback",
                description=(
                    "List the feedback given on a document and its segments, newest "
                    "first, with the reasons. Feedback on parts that have been "
                    "removed since is listed too."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "uri": {
                            "type": "string",
                            "description": "The URI of a document or a segment.",
                        },
                        "tenant_id": {
                            "type": "string",
                            "description": (
                                "Tenant that owns the document: the tenant_id of "
                                "the search result."
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "default": _DEFAULT_LIMIT,
                            "description": (
                                f"Maximum number of entries (default {_DEFAULT_LIMIT})."
                            ),
                        },
                    },
                    "required": ["uri", "tenant_id"],
                },
            ),
        ]

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        if name == "provide_feedback":
            return self._provide_feedback(arguments)
        if name == "list_feedback":
            return self._list_feedback(arguments)
        raise ValueError(f"Unsupported tool: {name}")

    def _provide_feedback(self, arguments: JsonObject) -> list[TextContent]:
        """Rate a record, and answer with its new score."""
        doc_id: float | None = arguments.get("doc_id")
        signal: float | None = arguments.get("signal")
        reason: str | None = arguments.get("reason")
        tombstone: bool | None = arguments.get("tombstone")
        tenant_id: str = arguments.get("tenant_id", "default")

        if doc_id is None or signal is None:
            raise ValueError("doc_id and signal are required")
        # JSON has one kind of number, so a client may write 3 as 3.0.
        if not -5 <= signal <= 5 or signal != int(signal):
            raise ValueError("Signal must be an integer from -5 to +5")

        storage = self.tenant_manager.get_adapter(tenant_id)
        feedback = storage.update_weight(
            doc_id=int(doc_id), signal=int(signal), tombstone=tombstone, reason=reason
        )
        result: JsonObject = {**feedback}
        if reason:
            result["reason"] = reason
        return [TextContent(type="text", text=json.dumps(result, indent=2))]

    def _list_feedback(self, arguments: JsonObject) -> list[TextContent]:
        """List the ratings of a document and its segments, newest first."""
        tenant_id: str = arguments["tenant_id"]
        uri: str = arguments["uri"]
        limit: int = arguments.get("limit", _DEFAULT_LIMIT)

        storage = self.tenant_manager.get_adapter(tenant_id)
        canonical, *enclosing = enclosing_uris(uri)
        entries: list[FeedbackLogEntry] = []
        # What the address is a part of is only asked if nothing is stored there.
        for spellings in [canonical, uri], *([address] for address in enclosing):
            entries = storage.read_feedback_log(spellings, limit)
            if entries or any(map(storage.find_root_documents, spellings)):
                break
        return [TextContent(type="text", text=json.dumps(entries, indent=2))]
