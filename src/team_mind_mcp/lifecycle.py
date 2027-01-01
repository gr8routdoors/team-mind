import contextlib
import importlib
import inspect
import json
import logging
from typing import Any, Literal

from jsonschema import Draft202012Validator
from mcp.types import TextContent, Tool

from team_mind_mcp.json_types import JsonObject, JsonSchema
from team_mind_mcp.plugins import (
    EventFilter,
    IngestObserver,
    IngestProcessor,
    Plugin,
    ToolProvider,
)
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.tenant_manager import TenantStorageManager

logger = logging.getLogger(__name__)

# The options of register_plugin that say what a processor receives.
_TYPE_OPTIONS: tuple[Literal["semantic_types", "supported_media_types"], ...] = (
    "semantic_types",
    "supported_media_types",
)
_LIST_OF_NAMES: JsonSchema = {"type": "array", "items": {"type": "string"}}
_EVENT_FILTER_SCHEMA: JsonSchema = {
    "type": "object",
    "properties": {
        "plugins": _LIST_OF_NAMES,
        "record_types": _LIST_OF_NAMES,
        "semantic_types": _LIST_OF_NAMES,
    },
    "additionalProperties": False,
}


class PluginLoader:
    """Imports and instantiates plugins from module paths."""

    @staticmethod
    def load(
        module_path: str,
        storage: TenantStorageManager | None = None,
        config: JsonObject | None = None,
    ) -> Plugin:
        """Load a plugin class from a dotted module path.

        module_path format: "package.module.ClassName"
        """
        parts = module_path.rsplit(".", 1)
        if len(parts) != 2:
            raise ValueError(
                f"Invalid module_path: {module_path}. Expected 'module.ClassName'."
            )

        module_name, class_name = parts
        try:
            module = importlib.import_module(module_name)
        except ImportError as e:
            raise ValueError(f"Could not import module '{module_name}': {e}") from e

        cls = getattr(module, class_name, None)
        if cls is None:
            raise ValueError(
                f"Class '{class_name}' not found in module '{module_name}'."
            )

        return _instantiate(cls, storage, config or {})

    @staticmethod
    def get_plugin_type(plugin: Plugin) -> str:
        """Determine the plugin type string from its interfaces."""
        types: list[str] = []
        if isinstance(plugin, ToolProvider):
            types.append("tool_provider")
        if isinstance(plugin, IngestProcessor):
            types.append("ingest_processor")
        if isinstance(plugin, IngestObserver):
            types.append("ingest_observer")
        return ",".join(types) if types else "unknown"


def _stored_event_filter(
    plugin_name: str, stored: JsonObject | None
) -> EventFilter | None:
    """The filter that was given when a plugin was added, or None if there is none.

    A filter stored by an earlier version may hold anything. One that can't be
    understood counts as none, because it could otherwise let every event through.
    """
    if stored is None:
        return None
    # SPEC-009 renamed doctypes to record types.
    renamed = {
        "record_types" if name == "doctypes" else name: value
        for name, value in stored.items()
        if value is not None
    }
    if Draft202012Validator(_EVENT_FILTER_SCHEMA).is_valid(renamed):
        return EventFilter(**renamed)
    logger.warning(
        "The stored event filter of plugin '%s' is not used, because it can't be "
        "understood: %s",
        plugin_name,
        stored,
    )
    return None


class LifecyclePlugin(ToolProvider):
    """MCP tools for dynamic plugin registration and management."""

    def __init__(self, registry: PluginRegistry, storage: TenantStorageManager):
        self.registry = registry
        self.storage = storage

    @property
    def name(self) -> str:
        return "lifecycle_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="register_plugin",
                description=(
                    "Dynamically register a new plugin from a Python module path. "
                    "Call it again for a registered plugin with other semantic_types "
                    "or supported_media_types to change those. Give the same config."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "module_path": {
                            "type": "string",
                            "description": (
                                "Dotted Python path to the plugin class (e.g., "
                                "'my_plugins.travel.TravelPlugin')."
                            ),
                        },
                        "config": {
                            "type": "object",
                            "description": "Optional plugin-specific configuration.",
                        },
                        "event_filter": {
                            **_EVENT_FILTER_SCHEMA,
                            "description": (
                                "For an observer: hear only of records from "
                                "these plugins, of these record types, with any "
                                "of these semantic types. A field that is left out "
                                "lets everything through. Takes the place of the "
                                "filter that the plugin declares."
                            ),
                        },
                        "semantic_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                'Semantic types this plugin handles. Use ["*"] for '
                                "wildcard (process all content)."
                            ),
                        },
                        "supported_media_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "description": (
                                "For a processor: receive only files of these media "
                                "types, in place of those the plugin declares. "
                                "'text/*' stands for every text type."
                            ),
                        },
                    },
                    "required": ["module_path"],
                },
            ),
            Tool(
                name="unregister_plugin",
                description=(
                    "Unregister a plugin by name. Its data stays. A core plugin that "
                    "only has tools is back after a restart. To bring back the "
                    "built-in Markdown plugin, register "
                    "team_mind_mcp.markdown.MarkdownPlugin with semantic_types, "
                    'such as ["*"].'
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "plugin_name": {
                            "type": "string",
                            "description": "Name of the plugin to unregister.",
                        }
                    },
                    "required": ["plugin_name"],
                },
            ),
            Tool(
                name="list_plugins",
                description=(
                    "List all registered plugins and their status. One that processes "
                    "documents is enabled once it has semantic types to receive."
                ),
                inputSchema={"type": "object", "properties": {}},
            ),
        ]

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        if name == "register_plugin":
            return await self._register(arguments)
        if name == "unregister_plugin":
            return await self._unregister(arguments)
        if name == "list_plugins":
            return await self._list()
        raise ValueError(f"Unsupported tool: {name}")

    async def _register(self, arguments: JsonObject) -> list[TextContent]:
        module_path: str | None = arguments.get("module_path")
        config: JsonObject | None = arguments.get("config")
        event_filter: dict[str, list[str]] | None = arguments.get("event_filter")
        semantic_types: list[str] | None = arguments.get("semantic_types")
        supported_media_types: list[str] | None = arguments.get("supported_media_types")

        if not module_path:
            raise ValueError("module_path is required")

        # Load and instantiate
        plugin = PluginLoader.load(module_path, storage=self.storage, config=config)

        if event_filter is not None and not isinstance(plugin, IngestObserver):
            raise ValueError(
                f"Plugin '{plugin.name}' is not an observer, so it takes no "
                "event_filter."
            )
        for option in _TYPE_OPTIONS:
            if option in arguments and not isinstance(plugin, IngestProcessor):
                raise ValueError(
                    f"Plugin '{plugin.name}' processes no files, so it takes no "
                    f"{option}."
                )

        if self.registry.is_registered(plugin.name):
            return self._change_types(plugin, arguments)

        # Register
        self.registry.register(
            plugin,
            semantic_types=semantic_types,
            supported_media_types=supported_media_types,
            event_filter=(
                EventFilter(**event_filter) if event_filter is not None else None
            ),
        )

        # Persist
        plugin_type = PluginLoader.get_plugin_type(plugin)
        self.storage.save_plugin_record(
            plugin_name=plugin.name,
            plugin_type=plugin_type,
            module_path=module_path,
            config=config,
            event_filter_json=event_filter,
            semantic_types=semantic_types,
            supported_media_types=supported_media_types,
        )

        tools_registered: list[str] = []
        if isinstance(plugin, ToolProvider):
            tools_registered = [t.name for t in plugin.get_tools()]

        result = {
            "status": "registered",
            "plugin_name": plugin.name,
            "plugin_type": plugin_type,
            "tools_registered": tools_registered,
            "semantic_types": semantic_types,
        }
        return [TextContent(type="text", text=json.dumps(result, indent=2))]

    def _change_types(self, plugin: Plugin, arguments: JsonObject) -> list[TextContent]:
        """Give a registered processor the types it is registered with now.

        Options that are left out stay as they are. The config counts as left out
        when it is empty.

        Raises:
            ValueError: If there is nothing to change, or something else to change.
        """
        registered = f"Plugin '{plugin.name}' is already registered."
        records = self.storage.get_enabled_plugin_records()
        record = next((r for r in records if r["plugin_name"] == plugin.name), None)
        if record is None or record["module_path"] != arguments["module_path"]:
            raise ValueError(registered)
        changed = {
            option
            for option in ("config", "event_filter", *_TYPE_OPTIONS)
            if option in arguments and arguments[option] != record[option]
        }
        if not arguments.get("config"):
            changed.discard("config")
        if not changed:
            raise ValueError(registered)
        fixed = sorted(changed.difference(_TYPE_OPTIONS))
        if fixed:
            raise ValueError(
                f"{registered} To change its {' and '.join(fixed)}, unregister it "
                "first. Its data stays."
            )

        semantic_types: list[str] | None = arguments.get(
            "semantic_types", record["semantic_types"]
        )
        supported_media_types: list[str] | None = arguments.get(
            "supported_media_types", record["supported_media_types"]
        )
        self.storage.save_plugin_record(
            plugin_name=plugin.name,
            plugin_type=record["plugin_type"],
            module_path=record["module_path"],
            config=record["config"],
            event_filter_json=record["event_filter"],
            semantic_types=semantic_types,
            supported_media_types=supported_media_types,
        )
        self.registry.set_processor_types(
            plugin.name, semantic_types, supported_media_types
        )
        result = {
            "status": "updated",
            "plugin_name": plugin.name,
            "semantic_types": semantic_types,
            "supported_media_types": supported_media_types,
        }
        return [TextContent(type="text", text=json.dumps(result, indent=2))]

    async def _unregister(self, arguments: JsonObject) -> list[TextContent]:
        plugin_name: str | None = arguments.get("plugin_name")
        if not plugin_name:
            raise ValueError("plugin_name is required")

        processors = self.registry.get_ingest_processors()
        processor = next((p for p in processors if p.name == plugin_name), None)
        removed_tools = self.registry.unregister(plugin_name)
        if not self.storage.disable_plugin_record(plugin_name) and processor:
            # A built-in processor has no record before it is removed.
            built_in = type(processor)
            self.storage.save_plugin_record(
                plugin_name=plugin_name,
                plugin_type=PluginLoader.get_plugin_type(processor),
                module_path=f"{built_in.__module__}.{built_in.__qualname__}",
                enabled=False,
            )

        result = {
            "status": "unregistered",
            "plugin_name": plugin_name,
            "tools_removed": removed_tools,
        }
        return [TextContent(type="text", text=json.dumps(result, indent=2))]

    def _status(self, plugin: Plugin) -> JsonObject:
        """Whether the plugin is enabled, and what a processor is enabled for."""
        if not isinstance(plugin, IngestProcessor):
            return {"enabled": True}
        semantic_types = self.registry.get_semantic_types(plugin)
        return {"enabled": bool(semantic_types), "semantic_types": semantic_types}

    async def _list(self) -> list[TextContent]:
        plugins: list[JsonObject] = []

        # Core plugins (from registry)
        seen: set[str] = set()
        for provider in self.registry.get_tool_providers():
            tools = [t.name for t in provider.get_tools()]
            plugins.append(
                {
                    "name": provider.name,
                    "plugin_type": PluginLoader.get_plugin_type(provider),
                    "tools": tools,
                    **self._status(provider),
                    "source": "runtime",
                }
            )
            seen.add(provider.name)

        for proc in self.registry.get_ingest_processors():
            if proc.name not in seen:
                plugins.append(
                    {
                        "name": proc.name,
                        "plugin_type": PluginLoader.get_plugin_type(proc),
                        "tools": [],
                        **self._status(proc),
                        "source": "runtime",
                    }
                )
                seen.add(proc.name)

        for obs in self.registry.get_ingest_observers():
            if obs.name not in seen:
                ef = self.registry.get_event_filter(obs)
                plugins.append(
                    {
                        "name": obs.name,
                        "plugin_type": PluginLoader.get_plugin_type(obs),
                        "tools": [],
                        **self._status(obs),
                        "event_filter": {
                            "plugins": ef.plugins,
                            "record_types": ef.record_types,
                            "semantic_types": ef.semantic_types,
                        }
                        if ef
                        else None,
                        "source": "runtime",
                    }
                )
                seen.add(obs.name)

        return [TextContent(type="text", text=json.dumps(plugins, indent=2))]


def _storage_arguments(
    signature: inspect.Signature, config: JsonObject, storage: TenantStorageManager
) -> tuple[tuple[TenantStorageManager, ...], dict[str, TenantStorageManager]]:
    """How a plugin's constructor takes the storage: by position, by name or not at all.

    The storage goes to the parameter ``storage``. If there is none, it goes to the
    first parameter, unless that is optional or is in the config. A class that takes
    any keyword then gets it as ``storage``, because it may pass that on.
    """
    parameters = signature.parameters.values()
    kinds = {parameter.kind for parameter in parameters}
    first = next(iter(parameters), None)
    by_name = (), {"storage": storage}
    if "storage" in signature.parameters:
        return by_name
    if (
        first
        and first.kind in (first.POSITIONAL_ONLY, first.POSITIONAL_OR_KEYWORD)
        and first.default is first.empty
        and first.name not in config
    ):
        return (storage,), {}
    if inspect.Parameter.VAR_KEYWORD in kinds:
        return by_name
    if inspect.Parameter.VAR_POSITIONAL in kinds:
        return (storage,), {}
    return (), {}


def _instantiate(
    cls: type[Any], storage: TenantStorageManager | None, config: JsonObject
) -> Plugin:
    """Create a plugin with its config, and with the storage if it takes that.

    Raises:
        ValueError: If the class doesn't take this config, or needs more.
    """
    if "storage" in config:
        raise ValueError("A config can't have 'storage': Team Mind provides that.")
    signature = inspect.signature(cls)
    args: tuple[TenantStorageManager, ...] = ()
    keywords: dict[str, TenantStorageManager] = {}
    if storage is not None:
        args, keywords = _storage_arguments(signature, config, storage)
    try:
        signature.bind(*args, **keywords, **config)
    except TypeError as error:
        raise ValueError(
            f"The config of {cls.__name__} doesn't fit ({error}): it was given "
            f"{sorted(config) or 'none'}, and the class takes {signature}."
        ) from error
    try:
        return cls(*args, **keywords, **config)
    except TypeError:
        if keywords and "storage" not in signature.parameters:
            # It takes any keyword, but may pass them to a class without a storage.
            with contextlib.suppress(TypeError):
                return cls(**config)
        raise


def load_persisted_plugins(
    storage: TenantStorageManager,
    registry: PluginRegistry,
) -> int:
    """Load enabled plugins from the persistence table on startup.

    Returns the number of plugins successfully loaded.
    Failed loads are logged as warnings but don't block startup.
    """
    records = storage.get_enabled_plugin_records()
    loaded = 0

    for record in records:
        try:
            plugin = PluginLoader.load(
                record["module_path"],
                storage=storage,
                config=record.get("config"),
            )
            registry.register(
                plugin,
                semantic_types=record.get("semantic_types"),
                supported_media_types=record.get("supported_media_types"),
                event_filter=_stored_event_filter(
                    record["plugin_name"], record.get("event_filter")
                ),
            )
            loaded += 1
            logger.info(f"Loaded persisted plugin: {record['plugin_name']}")
        except Exception as e:
            logger.warning(
                f"Failed to load plugin '{record['plugin_name']}' "
                f"from '{record['module_path']}': {e}"
            )

    return loaded
