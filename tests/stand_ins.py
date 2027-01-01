"""Stand-in plugins: they do as they are told and remember what they were given.

A test that needs a plugin with other behavior subclasses one of these.
"""

from collections.abc import Sequence
from typing import Any

from mcp.types import TextContent, Tool

from team_mind_mcp.ingestion import IngestionBundle, IngestionEvent
from team_mind_mcp.server import (
    EventFilter,
    IngestObserver,
    IngestProcessor,
    RecordTypeSpec,
    ToolProvider,
)


def open_record_type(
    name: str, description: str = "For a test.", *, submittable: bool = False
) -> RecordTypeSpec:
    """A record type that accepts any payload. Each plugin needs one of its own."""
    return RecordTypeSpec(
        name=name,
        description=description,
        schema={"type": "object"},
        submittable=submittable,
    )


class StandInProcessor(IngestProcessor):
    """Keeps the bundles it receives, and stores nothing, whatever it reports.

    Args:
        name: The plugin's name.
        version: The plugin's version.
        media_types: The media types it declares, or None for all of them.
        record_types: The record types it declares.
        events: What it reports for each bundle. By default, that is a ``note`` for
            all that is in the bundle.
    """

    def __init__(
        self,
        name: str = "processor",
        *,
        version: str = "0.0.0",
        media_types: list[str] | None = None,
        record_types: Sequence[RecordTypeSpec] = (),
        events: Sequence[IngestionEvent] | None = None,
    ) -> None:
        self._name = name
        self._version = version
        self._media_types = media_types
        self._record_types = record_types
        self._events = events
        self.received: list[IngestionBundle] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def version(self) -> str:
        return self._version

    @property
    def supported_media_types(self) -> list[str] | None:
        return self._media_types

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return list(self._record_types)

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        self.received.append(bundle)
        if self._events is not None:
            return list(self._events)
        return [IngestionEvent(plugin=self.name, record_type="note", uris=bundle.uris)]


class StandInObserver(IngestObserver):
    """Keeps the events it hears: one list in ``calls`` for each time it is called."""

    def __init__(
        self, name: str = "observer", *, event_filter: EventFilter | None = None
    ) -> None:
        self._name = name
        self._event_filter = event_filter
        self.calls: list[list[IngestionEvent]] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def event_filter(self) -> EventFilter | None:
        return self._event_filter

    async def on_ingest_complete(self, events: list[IngestionEvent]) -> None:
        self.calls.append(list(events))


class StandInToolProvider(ToolProvider):
    """Declares record types, and has tools that take no options and answer "ok"."""

    def __init__(
        self,
        name: str = "tool_provider",
        *,
        record_types: Sequence[RecordTypeSpec] = (),
        tools: Sequence[str] = (),
    ) -> None:
        self._name = name
        self._record_types = record_types
        self._tools = tools

    @property
    def name(self) -> str:
        return self._name

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return list(self._record_types)

    def get_tools(self) -> list[Tool]:
        schema: dict[str, Any] = {"type": "object", "properties": {}}
        return [
            Tool(name=tool, description="For a test.", inputSchema=schema)
            for tool in self._tools
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> list[TextContent]:
        del name, arguments
        return [TextContent(type="text", text="ok")]
