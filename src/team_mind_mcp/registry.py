"""Which plugins are registered, and what each of them handles."""

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from mcp.types import Tool

from team_mind_mcp.json_types import JsonObject, is_json_object
from team_mind_mcp.media_types import normalize_media_type
from team_mind_mcp.plugins import (
    ENVELOPE_FIELDS,
    EventFilter,
    IngestObserver,
    IngestProcessor,
    Plugin,
    RecordTypeSpec,
    ToolProvider,
)
from team_mind_mcp.reliability import require_reliability
from team_mind_mcp.tool_arguments import closed


def _require_object_schema(spec: RecordTypeSpec, label: str) -> None:
    """Refuse a record type whose schema doesn't check its records.

    JSON Schema ignores keywords that it doesn't know. So a bare property map, such
    as ``{"name": {"type": "string"}}``, would accept any payload.

    Raises:
        ValueError: The schema is missing, invalid or doesn't describe an object.
    """
    if not spec.schema:
        raise ValueError(
            f"{label} declares no schema: a non-empty JSON Schema is required for "
            "every record type (enforcement is mandatory — every write is validated)."
        )
    try:
        Draft202012Validator.check_schema(spec.schema)
    except SchemaError as error:
        raise ValueError(
            f"{label} declares an invalid JSON Schema: {error.message}"
        ) from error
    if not is_json_object(spec.schema) or spec.schema.get("type") != "object":
        raise ValueError(
            f'{label} must declare a schema with "type": "object" at its root and its '
            'fields under "properties"; a bare property map validates nothing.'
        )


def _refuse_envelope_fields(spec: RecordTypeSpec, label: str) -> None:
    """Refuse a payload schema that names a field of the record around the payload.

    Raises:
        ValueError: The schema names such a field.
    """
    properties: JsonObject = spec.schema.get("properties") or {}
    conflicts = sorted(properties.keys() & ENVELOPE_FIELDS)
    if conflicts:
        raise ValueError(
            f"{label} schema declares envelope field(s) {conflicts}: envelope fields "
            f"{sorted(ENVELOPE_FIELDS)} belong on the record, not in the payload "
            "schema."
        )


class PluginRegistry:
    """Manages the lifecycle and routing for all active plugins."""

    def __init__(self) -> None:
        self._tool_providers: dict[str, ToolProvider] = {}
        self._tool_routes: dict[str, ToolProvider] = {}
        self._ingest_processors: list[IngestProcessor] = []
        self._ingest_observers: list[IngestObserver] = []
        self._record_types: list[RecordTypeSpec] = []
        self._processor_semantic_types: dict[str, list[str] | None] = {}
        self._processor_media_types: dict[str, list[str]] = {}
        self._observer_event_filters: dict[str, EventFilter] = {}

    def _guard_record_types(
        self, record_types: list[RecordTypeSpec], plugin_name: str
    ) -> None:
        """Reject record types that can't be registered (SPEC-012).

        Every record type needs a schema that describes an object, and a reliability
        from 0.0 to 1.0 if it declares one. Callers can write a submittable one
        directly. So its schema may not name envelope fields, and only one plugin can
        declare it.

        Raises:
            ValueError: A record type can't be registered.
        """
        submittable_names: set[str] = set()
        for spec in record_types:
            label = f"Record type '{spec.name}' of plugin '{plugin_name}'"
            _require_object_schema(spec, label)
            if spec.default_reliability is not None:
                require_reliability(
                    spec.default_reliability, f"{label}: default_reliability"
                )
            # A spec holds the name of the one plugin that it belongs to.
            if spec.plugin != plugin_name and any(
                spec is registered for registered in self._record_types
            ):
                raise ValueError(
                    f"{label} is the same RecordTypeSpec object that plugin "
                    f"'{spec.plugin}' registered: each plugin needs its own."
                )
            if not spec.submittable:
                continue

            _refuse_envelope_fields(spec, label)
            if other := self.get_submittable_spec(spec.name):
                raise ValueError(
                    f"Submittable record type collision: '{spec.name}' is already "
                    f"declared as submittable by plugin '{other.plugin}' (rejected "
                    f"for plugin '{plugin_name}')."
                )
            if spec.name in submittable_names:
                raise ValueError(
                    f"Submittable record type collision: plugin '{plugin_name}' "
                    f"declares '{spec.name}' as submittable more than once."
                )
            submittable_names.add(spec.name)

    def _guard_tool_names(self, names: list[str]) -> None:
        """Reject tools whose name is taken, or used twice.

        Raises:
            ValueError: A tool can't be registered.
        """
        for position, name in enumerate(names):
            if name in self._tool_routes:
                raise ValueError(f"Tool collision: {name} is already registered.")
            if name in names[:position]:
                raise ValueError(f"Tool collision: {name} is declared twice.")

    def register(
        self,
        plugin: Plugin,
        semantic_types: list[str] | None = None,
        *,
        supported_media_types: list[str] | None = None,
        event_filter: EventFilter | None = None,
    ) -> None:
        """Register a new plugin (Tools, Processors, Observers, or any combination).

        Args:
            plugin: The plugin to register.
            semantic_types: The semantic types that a processor receives.
            supported_media_types: The media types that a processor receives, in
                place of those it declares.
            event_filter: The events that an observer hears, in place of those it
                declares.

        Raises:
            ValueError: The plugin declares a record type or a tool that can't be
                registered. Nothing of it is then registered.
        """
        # Everything is checked first, so a rejected plugin leaves no partial state
        # behind (SPEC-012 STORY-001).
        record_types = (
            list(plugin.record_types)
            if isinstance(plugin, (ToolProvider, IngestProcessor))
            else []
        )
        self._guard_record_types(record_types, plugin.name)
        tool_names = (
            [tool.name for tool in plugin.get_tools()]
            if isinstance(plugin, ToolProvider)
            else []
        )
        self._guard_tool_names(tool_names)

        if isinstance(plugin, ToolProvider):
            self._tool_providers[plugin.name] = plugin
            self._tool_routes.update(dict.fromkeys(tool_names, plugin))

        if isinstance(plugin, IngestProcessor):
            self._ingest_processors.append(plugin)
            self.set_processor_types(plugin.name, semantic_types, supported_media_types)

        if isinstance(plugin, IngestObserver):
            self._ingest_observers.append(plugin)
            if event_filter is not None:
                self._observer_event_filters[plugin.name] = event_filter

        for spec in record_types:
            spec.plugin = plugin.name
        self._record_types += record_types

    def set_processor_types(
        self,
        plugin_name: str,
        semantic_types: list[str] | None,
        supported_media_types: list[str] | None,
    ) -> None:
        """Set what a processor receives from the next ingestion on.

        Args:
            plugin_name: The processor's name.
            semantic_types: The semantic types it receives, or None for nothing.
            supported_media_types: The media types it receives, or None for those
                it declares.
        """
        self._processor_semantic_types[plugin_name] = semantic_types
        self._processor_media_types.pop(plugin_name, None)
        if supported_media_types is not None:
            self._processor_media_types[plugin_name] = [
                normalize_media_type(media_type) for media_type in supported_media_types
            ]

    def unregister(self, plugin_name: str) -> list[str]:
        """Remove a plugin, and return the names of the tools that went with it."""
        removed_tools: list[str] = []

        if plugin_name in self._tool_providers:
            provider = self._tool_providers.pop(plugin_name)
            for tool in provider.get_tools():
                self._tool_routes.pop(tool.name, None)
                removed_tools.append(tool.name)

        self._ingest_processors = [
            processor
            for processor in self._ingest_processors
            if processor.name != plugin_name
        ]
        self._ingest_observers = [
            observer
            for observer in self._ingest_observers
            if observer.name != plugin_name
        ]
        self._record_types = [
            spec for spec in self._record_types if spec.plugin != plugin_name
        ]
        self._processor_semantic_types.pop(plugin_name, None)
        self._processor_media_types.pop(plugin_name, None)
        self._observer_event_filters.pop(plugin_name, None)

        return removed_tools

    def get_all_tools(self) -> list[Tool]:
        """All tools of the registered providers, as they are offered to callers."""
        return [
            tool.model_copy(update={"inputSchema": closed(tool.inputSchema)})
            for provider in self._tool_providers.values()
            for tool in provider.get_tools()
        ]

    def get_plugin_for_tool(self, tool_name: str) -> ToolProvider | None:
        """Find the provider responsible for a specific tool."""
        return self._tool_routes.get(tool_name)

    def get_plugins(self) -> list[Plugin]:
        """Return each plugin once: first what has tools, then processors, observers."""
        by_name: dict[str, Plugin] = {}
        for plugin in (
            *self._tool_providers.values(),
            *self._ingest_processors,
            *self._ingest_observers,
        ):
            by_name.setdefault(plugin.name, plugin)
        return list(by_name.values())

    def is_registered(self, plugin_name: str) -> bool:
        """Whether a plugin of this name is registered, whatever it does."""
        return any(plugin.name == plugin_name for plugin in self.get_plugins())

    def get_ingest_processors(self) -> list[IngestProcessor]:
        """Return the ordered list of ingestion processors."""
        return self._ingest_processors

    def get_processors_for_semantic_types(
        self, semantic_types: list[str]
    ) -> list[IngestProcessor]:
        """Return the processors that receive content of any of these semantic types.

        One that is registered for ``["*"]`` receives everything, and is the only
        kind that receives content without a semantic type. One that is registered
        without semantic types is not enabled yet, so it receives nothing.
        """
        wanted = {"*", *semantic_types}
        return [
            processor
            for processor in self._ingest_processors
            if not wanted.isdisjoint(self.get_semantic_types(processor))
        ]

    def get_semantic_types(self, processor: IngestProcessor) -> list[str]:
        """The semantic types a processor receives. With none it isn't enabled."""
        return self._processor_semantic_types.get(processor.name) or []

    def get_media_types(self, processor: IngestProcessor) -> list[str] | None:
        """The media types a processor receives, or None for all of them."""
        return self._processor_media_types.get(
            processor.name, processor.supported_media_types
        )

    def get_ingest_observers(self) -> list[IngestObserver]:
        """Return the ordered list of ingestion observers."""
        return self._ingest_observers

    def get_event_filter(self, observer: IngestObserver) -> EventFilter | None:
        """The events an observer hears, or None for all of them."""
        return self._observer_event_filters.get(observer.name, observer.event_filter)

    def get_record_type_catalog(self) -> list[RecordTypeSpec]:
        """All record types across all registered plugins."""
        return list(self._record_types)

    def get_record_types_for_plugin(self, plugin_name: str) -> list[RecordTypeSpec]:
        """What record types does a specific plugin declare?"""
        return [spec for spec in self._record_types if spec.plugin == plugin_name]

    def get_plugins_for_record_type(self, record_type: str) -> list[str]:
        """Which plugins produce a given record type?"""
        return [spec.plugin for spec in self._record_types if spec.name == record_type]

    def get_submittable_spec(self, record_type: str) -> RecordTypeSpec | None:
        """Return the record type of this name that callers can write to directly.

        At most one plugin declares it. Without one, the answer is None.
        """
        for spec in self._record_types:
            if spec.submittable and spec.name == record_type:
                return spec
        return None
