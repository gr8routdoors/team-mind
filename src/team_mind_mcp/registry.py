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


class PluginRegistry:
    """Manages the lifecycle and routing for all active plugins."""

    def __init__(self) -> None:
        self._tool_providers: dict[str, ToolProvider] = {}
        self._tool_routes: dict[str, ToolProvider] = {}
        self._ingest_processors: list[IngestProcessor] = []
        self._ingest_observers: list[IngestObserver] = []
        self._record_type_catalog: list[RecordTypeSpec] = []
        self._record_types_by_plugin: dict[str, list[RecordTypeSpec]] = {}
        self._processor_semantic_types: dict[str, list[str] | None] = {}
        self._processor_media_types: dict[str, list[str]] = {}
        self._observer_event_filters: dict[str, EventFilter] = {}
        self._submittable_specs: dict[str, RecordTypeSpec] = {}

    def _guard_record_types(
        self, record_types: list[RecordTypeSpec], plugin_name: str
    ) -> None:
        """Validate a plugin's record types before any registration mutation.

        Runs before the registry mutates any state so a rejected plugin is not
        partially registered (SPEC-012 STORY-001).

        For **every** record type this enforces:
          - a non-empty JSON Schema (missing/empty schema is rejected);
          - that the schema is valid and describes an object. JSON Schema
            ignores keywords it does not know, so without this a bare property
            map (``{"name": {"type": "string"}}``) would register and then
            accept any payload;
          - that a declared ``default_reliability`` is from 0.0 to 1.0; and
          - that the spec is not an object that another plugin registered, because
            a spec holds the name of the one plugin that it belongs to.

        Additionally, for each ``submittable`` record type this enforces:
          - no envelope field declared as a schema property; and
          - a single submittable declarer per ``record_type`` name.

        The mandatory-schema guard applies to ALL record types (SPEC-012
        STORY-005: enforcement is mandatory — every record type declares a
        schema, validated on every write). The envelope-field and
        single-declarer guards stay scoped to ``submittable`` types because they
        are inherently about the external push contract.

        Raises:
            ValueError: if any record type violates a guard.
        """
        submittable_names: set[str] = set()
        for spec in record_types:
            label = f"Record type '{spec.name}' of plugin '{plugin_name}'"

            # Mandatory schema — ALL record types (submittable or not).
            if not spec.schema:
                raise ValueError(
                    f"{label} declares no schema: a non-empty "
                    "JSON Schema is required for every record type (enforcement "
                    "is mandatory — every write is validated)."
                )
            try:
                Draft202012Validator.check_schema(spec.schema)
            except SchemaError as exc:
                raise ValueError(
                    f"{label} declares an invalid JSON Schema: {exc.message}"
                ) from exc
            if not is_json_object(spec.schema) or spec.schema.get("type") != "object":
                raise ValueError(
                    f'{label} must declare a schema with "type": "object" at '
                    'its root and its fields under "properties"; a bare property '
                    "map validates nothing."
                )

            if spec.default_reliability is not None:
                require_reliability(
                    spec.default_reliability, f"{label}: default_reliability"
                )

            for known in self._record_type_catalog:
                if known is spec and known.plugin != plugin_name:
                    raise ValueError(
                        f"{label} is the same RecordTypeSpec object that plugin "
                        f"'{known.plugin}' registered: each plugin needs its own."
                    )

            # The remaining guards are inherent to the external push contract.
            if not spec.submittable:
                continue

            properties: JsonObject = spec.schema.get("properties") or {}
            envelope_conflicts = sorted(properties.keys() & ENVELOPE_FIELDS)
            if envelope_conflicts:
                raise ValueError(
                    f"{label} schema declares envelope "
                    f"field(s) {envelope_conflicts}: envelope fields "
                    f"{sorted(ENVELOPE_FIELDS)} belong on the record, not in "
                    "the payload schema."
                )

            existing = self._submittable_specs.get(spec.name)
            if existing is not None:
                raise ValueError(
                    f"Submittable record type collision: '{spec.name}' is "
                    f"already declared as submittable by plugin "
                    f"'{existing.plugin}' (rejected for plugin '{plugin_name}')."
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
        declared_record_types = (
            plugin.record_types
            if isinstance(plugin, (ToolProvider, IngestProcessor))
            else []
        )
        self._guard_record_types(declared_record_types, plugin.name)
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

        # Collect record types from any interface that declares them
        if isinstance(plugin, (ToolProvider, IngestProcessor)):
            plugin_record_types = plugin.record_types
            if plugin_record_types:
                stamped: list[RecordTypeSpec] = []
                for dt in plugin_record_types:
                    dt.plugin = plugin.name
                    stamped.append(dt)
                    if dt.submittable:
                        # Uniqueness already checked in _guard_record_types.
                        self._submittable_specs[dt.name] = dt
                self._record_type_catalog.extend(stamped)
                self._record_types_by_plugin[plugin.name] = stamped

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
            p for p in self._ingest_processors if p.name != plugin_name
        ]
        self._ingest_observers = [
            o for o in self._ingest_observers if o.name != plugin_name
        ]
        self._record_type_catalog = [
            dt for dt in self._record_type_catalog if dt.plugin != plugin_name
        ]
        self._record_types_by_plugin.pop(plugin_name, None)
        self._processor_semantic_types.pop(plugin_name, None)
        self._processor_media_types.pop(plugin_name, None)
        self._observer_event_filters.pop(plugin_name, None)
        self._submittable_specs = {
            name: spec
            for name, spec in self._submittable_specs.items()
            if spec.plugin != plugin_name
        }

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

    def is_registered(self, plugin_name: str) -> bool:
        """Whether a plugin of this name is registered, whatever it does."""
        return plugin_name in self._tool_providers or any(
            plugin.name == plugin_name
            for plugin in (*self._ingest_processors, *self._ingest_observers)
        )

    def get_tool_providers(self) -> list[ToolProvider]:
        """Return the plugins that offer tools."""
        return list(self._tool_providers.values())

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
        result: list[IngestProcessor] = []
        for proc in self._ingest_processors:
            registered = self._processor_semantic_types.get(proc.name)
            if registered is None:
                continue  # available but not enabled
            if "*" in registered or (
                semantic_types and any(st in registered for st in semantic_types)
            ):
                result.append(proc)
        return result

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
        return list(self._record_type_catalog)

    def get_record_types_for_plugin(self, plugin_name: str) -> list[RecordTypeSpec]:
        """What record types does a specific plugin declare?"""
        return list(self._record_types_by_plugin.get(plugin_name, []))

    def get_plugins_for_record_type(self, record_type_name: str) -> list[str]:
        """Which plugins produce a given record type?"""
        return [
            dt.plugin for dt in self._record_type_catalog if dt.name == record_type_name
        ]

    def get_submittable_spec(self, record_type: str) -> RecordTypeSpec | None:
        """Return the sole submittable declarer's spec for a record type.

        Args:
            record_type: The record type name to look up.

        Returns:
            The single submittable ``RecordTypeSpec`` for that name, or ``None``
            if no submittable declarer is registered.
        """
        return self._submittable_specs.get(record_type)
