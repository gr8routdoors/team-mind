"""What a plugin can be, what it declares, and what it is given and returns."""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from typing import Any, ClassVar, TypeAlias

from mcp.types import TextContent, Tool

from team_mind_mcp.json_types import JsonObject, JsonSchema
from team_mind_mcp.storage import StorageAdapter


@dataclass
class RecordTypeSpec:
    """Declares a document type that a plugin produces.

    The ``schema`` is a JSON Schema describing the ``metadata`` sub-document
    (the payload) 1:1. It is mandatory for every record type: it must be a valid
    JSON Schema with ``"type": "object"`` at its root, which
    :meth:`PluginRegistry.register` checks (SPEC-012). It must describe the
    payload only — envelope fields (see :data:`ENVELOPE_FIELDS`) live on the
    containing record, and a ``submittable`` type that declares one is rejected.
    """

    name: str
    description: str
    schema: JsonSchema = field(default_factory=dict[str, Any])
    plugin: str = ""
    decay_half_life_days: float | None = None
    default_reliability: float | None = None
    submittable: bool = False
    embed_source: list[str] | None = None


# Envelope fields live on the containing record (columns today, Mongo top-level
# fields later), never inside a record type's payload schema. A submittable
# record type declaring any of these as a JSON Schema property is rejected at
# registration (SPEC-012 STORY-001).
ENVELOPE_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "uri",
        "plugin",
        "record_type",
        "parent_id",
        "semantic_type",
        "media_type",
        "plugin_version",
        "content_hash",
        "vector",
        "tenant",
    }
)


@dataclass
class IngestionEvent:
    """Structured event describing what an IngestProcessor wrote during ingestion."""

    plugin: str
    record_type: str
    uris: list[str] = field(default_factory=list[str])
    doc_ids: list[int] = field(default_factory=list[int])
    semantic_types: list[str] = field(default_factory=list[str])
    tenant_id: str = "default"


@dataclass
class IngestionContext:
    """Per-URI context provided to processors during ingestion.

    The platform builds this by looking up existing documents for each URI.
    Processors use it to decide: skip, re-process, or wipe-and-replace.
    """

    uri: str
    is_update: bool = False
    content_changed: bool | None = None
    plugin_version_changed: bool = False
    previous_doc_ids: list[int] = field(default_factory=list[int])
    previous_content_hash: str | None = None
    previous_plugin_version: str | None = None


@dataclass
class IngestionBundle:
    uris: list[str]
    events: list[IngestionEvent] = field(default_factory=list[IngestionEvent])
    contexts: dict[str, IngestionContext] = field(
        default_factory=dict[str, IngestionContext]
    )
    semantic_types: list[str] = field(default_factory=list[str])
    reliability_hint: float | None = None
    tenant_id: str = "default"
    storage: StorageAdapter | None = None
    # By-value ingestion (SPEC-012 STORY-006): inline content supplied by the
    # caller keyed by URI. When a URI appears here the processor uses this
    # content directly (no fetch). ``declared_media_types`` carries the caller's
    # declared media type for such items (required when content is present),
    # used for routing/filtering in place of the extension-based lookup.
    contents: dict[str, str] = field(default_factory=dict[str, str])
    declared_media_types: dict[str, str] = field(default_factory=dict[str, str])
    # Items that could not be read, each with the reason. A processor adds to the
    # failures of the bundle it is given, and goes on with the other items.
    failures: dict[str, str] = field(default_factory=dict[str, str])
    # The rest is filled in by the pipeline once the processors are done.
    # Items that no enabled processor accepts, each with its media type.
    unaccepted: dict[str, str] = field(default_factory=dict[str, str])
    # Processors that raised, each with the error.
    plugin_errors: dict[str, str] = field(default_factory=dict[str, str])
    # Items that at least one processor stored something for.
    stored_uris: list[str] = field(default_factory=list[str])
    # Items that were read and gave a processor nothing new to store.
    unchanged_uris: list[str] = field(default_factory=list[str])
    # Items that a processor may have stored part of before it raised, and that no
    # other processor stored.
    uncertain_uris: list[str] = field(default_factory=list[str])


class ToolProvider(ABC):
    """Base interface for plugins that expose MCP Tools.

    The gateway checks each call against the tool's ``inputSchema``, and refuses one
    that doesn't fit. For a tool that answers for each item of a list by itself, name
    the list in ``lists_judged_by_item``. The gateway then leaves its items to
    ``call_tool``, so a bad one doesn't refuse the others.
    """

    # Tool name -> the arguments whose items it judges.
    lists_judged_by_item: ClassVar[Mapping[str, Set[str]]] = {}

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        """Declare document types this plugin produces. Override to declare."""
        return []

    def get_tools(self) -> list[Tool]:
        """Return a list of MCP Tools exposed by this plugin."""
        return []

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        """Execute a tool by name."""
        raise NotImplementedError


class IngestProcessor(ABC):
    """Base interface for plugins that do ingestion work.

    Processors receive raw IngestionBundles (URIs), parse/chunk/embed content,
    write to storage, and return IngestionEvents describing what they wrote.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    def version(self) -> str:
        """Plugin version. Override to declare. Used for version-aware re-ingestion."""
        return "0.0.0"

    @property
    def supported_media_types(self) -> list[str] | None:
        """Media types this processor accepts. Override to restrict.

        Returns:
            A list of MIME type strings (e.g. ``["text/markdown", "text/plain"]``
            or ``["text/*"]``),
            or ``None`` to accept all URIs (default, backward-compatible).
        """
        return None

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        """Declare document types this plugin produces. Override to declare."""
        return []

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        """Store what the bundle names, and return events for what was written.

        Override to store something: by default, nothing is.
        """
        del bundle
        return []


@dataclass
class EventFilter:
    """Optional filter for observer event subscriptions.

    None fields mean "match all" (fire hose). Set fields restrict to listed values.
    """

    plugins: list[str] | None = None
    record_types: list[str] | None = None
    semantic_types: list[str] | None = None

    def lets_by(self, event: IngestionEvent) -> bool:
        """Whether the observer wants to hear of this event."""
        return (
            (self.plugins is None or event.plugin in self.plugins)
            and (self.record_types is None or event.record_type in self.record_types)
            and (
                self.semantic_types is None
                or any(name in self.semantic_types for name in event.semantic_types)
            )
        )


class IngestObserver(ABC):
    """Base interface for plugins that react to completed ingestion.

    Observers receive structured IngestionEvents after all processors have
    finished. They do not process raw URIs — they react to what was written
    (e.g., auditing, notifications, cross-plugin triggers).
    """

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    def event_filter(self) -> EventFilter | None:
        """Which events to hear of, or None for all of them. Override to restrict."""
        return None

    async def on_ingest_complete(self, events: list[IngestionEvent]) -> None:
        """Called after all processors finish with the collected events.

        Override to react to them: by default, nothing happens.
        """
        del events


# What can be registered. A plugin can be any combination of the three.
Plugin: TypeAlias = ToolProvider | IngestProcessor | IngestObserver
