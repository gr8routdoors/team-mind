"""The tools that rate or hide a record, and list the ratings with their reasons."""

import json

from mcp.types import TextContent, Tool

from team_mind_mcp.file_uris import addresses_to_try
from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.storage import Feedback, FeedbackEntry, RecordStore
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
            return await self._provide_feedback(arguments)
        if name == "list_feedback":
            return await self._list_feedback(arguments)
        raise ValueError(f"Unsupported tool: {name}")

    async def _provide_feedback(self, arguments: JsonObject) -> list[TextContent]:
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

        record_id = int(doc_id)
        feedback = Feedback(signal=int(signal), hidden=tombstone, reason=reason)
        with self.tenant_manager.keep_open(tenant_id) as records:
            rated = await records.add_feedback(record_id, feedback)

        result: JsonObject = {
            "doc_id": record_id,
            "usage_score": rated.score,
            "signal_count": rated.ratings,
            "tombstoned": rated.hidden,
            "last_accessed": rated.last_feedback_at,
        }
        if reason:
            result["reason"] = reason
        return [TextContent(type="text", text=json.dumps(result, indent=2))]

    async def _list_feedback(self, arguments: JsonObject) -> list[TextContent]:
        """List the ratings of a document and its segments, newest first."""
        tenant_id: str = arguments["tenant_id"]
        uri: str = arguments["uri"]
        limit: int = arguments.get("limit", _DEFAULT_LIMIT)

        with self.tenant_manager.keep_open(tenant_id) as records:
            entries = await _find_feedback(records, uri, limit)
        listed = [_show(entry) for entry in entries]
        return [TextContent(type="text", text=json.dumps(listed, indent=2))]


async def _find_feedback(
    records: RecordStore, uri: str, limit: int
) -> list[FeedbackEntry]:
    """Find the feedback on what a URI names, or else on what that is a part of.

    The latter is only asked for if nothing is stored under the URI.
    """
    for spellings in addresses_to_try(uri):
        entries = await records.feedback_at(spellings, limit=limit)
        if entries:
            return entries
        # Without feedback, this is still the right place if something is stored here.
        for spelling in spellings:
            if await records.documents_at(spelling):
                return []
    return []


def _show(entry: FeedbackEntry) -> JsonObject:
    """One call that gave feedback, as clients see it."""
    return {
        "doc_id": entry.record_id,
        "uri": entry.uri,
        "plugin": entry.plugin,
        "record_type": entry.record_type,
        "signal": entry.signal,
        "tombstone": entry.hidden,
        "reason": entry.reason,
        "created_at": entry.created_at,
    }
