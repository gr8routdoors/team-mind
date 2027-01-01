"""Plugins a third party might write, added through ``register_plugin``.

They use only what the plugin developer guide documents.
"""

import json
from pathlib import Path
from typing import Any

from mcp.types import TextContent, Tool

from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionEvent,
    IngestObserver,
    IngestProcessor,
    RecordTypeSpec,
    ToolProvider,
)
from team_mind_mcp.storage import SearchFilters
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.toolkit import write_record


class Journal(ToolProvider):
    """Accepts dated journal entries that lose their weight as they age."""

    def __init__(
        self,
        storage: TenantStorageManager,
        half_life_days: float | None = None,
        default_reliability: float | None = None,
    ) -> None:
        self._storage = storage
        self._half_life_days = half_life_days
        self._default_reliability = default_reliability

    @property
    def name(self) -> str:
        return "journal"

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return [
            RecordTypeSpec(
                name="journal_entry",
                description="A journal entry.",
                schema={
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "mood": {"type": "string"},
                    },
                    "required": ["text"],
                },
                submittable=True,
                embed_source=["text"],
                decay_half_life_days=self._half_life_days,
                default_reliability=self._default_reliability,
            )
        ]

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="count_journal_entries",
                description="Count the stored journal entries.",
                inputSchema={"type": "object", "properties": {}},
            )
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> list[TextContent]:
        del name, arguments
        entries = await self._storage.get_adapter("default").find_best_rated(
            limit=100, filters=SearchFilters(record_types=["journal_entry"])
        )
        return [TextContent(type="text", text=str(len(entries)))]


class SearchImpostor(ToolProvider):
    """Offers a tool whose name is already taken."""

    @property
    def name(self) -> str:
        return "search_impostor"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name=tool,
                description="A clash.",
                inputSchema={"type": "object", "properties": {}},
            )
            for tool in ("impostor_action", "semantic_search")
        ]


class EventLog(IngestObserver):
    """Writes every event it is told about to a file, one JSON object a line."""

    def __init__(self, storage: TenantStorageManager, path: str) -> None:
        del storage
        self._path = Path(path)

    @property
    def name(self) -> str:
        return "event_log"

    async def on_ingest_complete(self, events: list[IngestionEvent]) -> None:
        with self._path.open("a") as log:
            for event in events:
                line = {"record_type": event.record_type, "uris": event.uris}
                log.write(json.dumps(line) + "\n")


class FileNames(IngestProcessor):
    """Records the name of every file it is given."""

    @property
    def name(self) -> str:
        return "file_names"

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return [
            RecordTypeSpec(
                name="file_name",
                description="The name of an ingested file.",
                schema={
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
                embed_source=["name"],
                plugin=self.name,
            )
        ]

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        [spec] = self.record_types
        events: list[IngestionEvent] = []
        for uri in bundle.uris:
            doc_id = write_record(
                bundle.storage,
                spec.name,
                {"name": uri.rsplit("/", 1)[-1]},
                uri,
                spec=spec,
                context=bundle.contexts.get(uri),
            )
            events.append(
                IngestionEvent(
                    plugin=self.name,
                    record_type=spec.name,
                    uris=[uri],
                    doc_ids=[doc_id],
                )
            )
        return events


class AlwaysFails(IngestProcessor):
    """Accepts everything and then breaks."""

    @property
    def name(self) -> str:
        return "always_fails"

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        del bundle
        raise RuntimeError("this plugin is broken")
