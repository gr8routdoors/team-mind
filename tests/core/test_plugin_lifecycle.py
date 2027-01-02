"""
SPEC-006 / STORY-003: Plugin State Persistence Table
SPEC-006 / STORY-004: Dynamic Registration MCP Tools
SPEC-006 / STORY-005: Plugin Loader & Startup Recovery

The table is in the ``system.sqlite`` of all tenants (SPEC-010 / STORY-001).
"""

from typing import Any

import pytest
from loadable_plugins import (
    OBSERVER,
    PROCESSOR,
    TOOL_PLUGIN,
    SampleIngestProcessor,
    SampleObserverPlugin,
    SampleToolPlugin,
)
from stand_ins import StandInProcessor, StandInToolProvider
from tool_calls import ask

from team_mind_mcp.lifecycle import (
    LifecyclePlugin,
    load_persisted_plugins,
    load_plugin,
    plugin_type,
)
from team_mind_mcp.plugins import (
    EventFilter,
    IngestObserver,
    IngestProcessor,
    ToolProvider,
)
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import PluginRecord, Storage


@pytest.fixture
def lifecycle(registry: PluginRegistry, storage: Storage) -> LifecyclePlugin:
    """The lifecycle plugin of a running Team Mind with no other plugin."""
    plugin = LifecyclePlugin(registry, storage)
    registry.register(plugin)
    return plugin


async def save_plugin(storage: Storage, name: str, kind: str, module_path: str) -> None:
    """Save the record of a plugin that was added without any options."""
    record = PluginRecord(name=name, plugin_type=kind, module_path=module_path)
    await storage.save_plugin(record)


def tool_names(registry: PluginRegistry) -> list[str]:
    return [tool.name for tool in registry.get_all_tools()]


# --- STORY-003: Plugin State Persistence Table ---


async def test_a_plugin_record_is_kept_whole(storage: Storage) -> None:
    """
    AC-002: Save Plugin Record
    AC-006: Event Filter Serialized as JSON
    """
    # Given a saved plugin record with a config and an event filter
    saved = PluginRecord(
        name="test_plugin",
        plugin_type="tool_provider",
        module_path="my_plugins.TestPlugin",
        config={"key": "value"},
        event_filter={"plugins": ["a"], "record_types": ["b"]},
    )
    await storage.save_plugin(saved)

    # When it is retrieved, then all of it comes back
    assert await storage.enabled_plugins() == [saved]


async def test_a_disabled_plugin_record_stays_but_is_not_listed(
    storage: Storage,
) -> None:
    """
    AC-003: Retrieve Enabled Plugins
    AC-004: Disable Plugin
    """
    # Given three plugin records
    for name in ("p1", "p2", "p3"):
        await save_plugin(storage, name, "tool_provider", f"mod.{name}")

    # When one is disabled
    assert await storage.disable_plugin("p3") is True

    # Then only the others are listed, and its row still exists
    enabled = await storage.enabled_plugins()
    assert [record.name for record in enabled] == ["p1", "p2"]
    assert await storage.has_plugin("p3") is True


# --- STORY-004: Dynamic Registration MCP Tools ---


@pytest.mark.usefixtures("lifecycle")
def test_the_lifecycle_tools_are_offered(registry: PluginRegistry) -> None:
    """AC-001: Tools Registered"""
    assert tool_names(registry) == [
        "register_plugin",
        "unregister_plugin",
        "list_plugins",
    ]


async def test_a_plugin_is_registered_by_its_module_path(
    lifecycle: LifecyclePlugin, registry: PluginRegistry, storage: Storage
) -> None:
    """
    AC-002: Register Plugin Successfully
    AC-003: Registered Plugin Tools Visible
    """
    # Given the module path of a plugin with a tool
    # When it is registered
    answer = await ask(lifecycle, "register_plugin", module_path=TOOL_PLUGIN)

    # Then the answer names the plugin and its tool
    assert answer["status"] == "registered"
    assert answer["plugin_name"] == "sample_tool"
    assert answer["tools_registered"] == ["sample_action"]

    # And the tool is offered, and the plugin is saved for the next start
    assert "sample_action" in tool_names(registry)
    [record] = await storage.enabled_plugins()
    assert record.module_path == TOOL_PLUGIN


async def test_unregistering_a_plugin_removes_its_tools(
    lifecycle: LifecyclePlugin, registry: PluginRegistry, storage: Storage
) -> None:
    """AC-004: Unregister Plugin Removes Tools"""
    # Given a registered plugin with a tool
    await ask(lifecycle, "register_plugin", module_path=TOOL_PLUGIN)

    # When it is unregistered
    answer = await ask(lifecycle, "unregister_plugin", plugin_name="sample_tool")

    # Then its tool is gone, and the answer says so
    assert answer["status"] == "unregistered"
    assert answer["tools_removed"] == ["sample_action"]
    assert "sample_action" not in tool_names(registry)

    # And it is disabled for the next start
    assert await storage.enabled_plugins() == []
    assert await storage.has_plugin("sample_tool") is True


async def test_the_roster_has_core_and_added_plugins(
    lifecycle: LifecyclePlugin,
) -> None:
    """AC-005: List Plugins Returns Roster"""
    # Given a plugin that was added to a core one
    await ask(lifecycle, "register_plugin", module_path=TOOL_PLUGIN)

    # When the plugins are listed, then both are there
    plugins = await ask(lifecycle, "list_plugins")
    assert [plugin["name"] for plugin in plugins] == ["lifecycle_plugin", "sample_tool"]


async def test_a_module_path_that_cannot_be_imported_is_an_error(
    lifecycle: LifecyclePlugin,
) -> None:
    """AC-006: Invalid Module Path Errors"""
    with pytest.raises(ValueError, match="Could not import module"):
        await ask(lifecycle, "register_plugin", module_path="nonexistent.module.Plugin")


async def test_registering_again_changes_only_the_types_given(
    lifecycle: LifecyclePlugin, registry: PluginRegistry, storage: Storage
) -> None:
    """SPEC-008 STORY-003 AC-004: other semantic types need no new installation"""
    # Given a processor with a semantic type and a media type
    await ask(
        lifecycle,
        "register_plugin",
        module_path=PROCESSOR,
        semantic_types=["designs"],
        supported_media_types=["text/html"],
    )
    [processor] = registry.get_ingest_processors()

    # When it is registered again with one more semantic type
    answer = await ask(
        lifecycle,
        "register_plugin",
        module_path=PROCESSOR,
        semantic_types=["designs", "notes"],
    )

    # Then the same processor receives that type too, now and after a restart
    assert answer == {
        "status": "updated",
        "plugin_name": processor.name,
        "semantic_types": ["designs", "notes"],
        "supported_media_types": ["text/html"],
    }
    assert registry.get_processors_for_semantic_types(["notes"]) == [processor]
    assert registry.get_media_types(processor) == ["text/html"]
    [record] = await storage.enabled_plugins()
    assert record.semantic_types == ["designs", "notes"]
    assert record.supported_media_types == ["text/html"]


async def test_registering_again_changes_the_media_types(
    lifecycle: LifecyclePlugin, registry: PluginRegistry
) -> None:
    # Given a processor that receives web pages
    await ask(
        lifecycle,
        "register_plugin",
        module_path=PROCESSOR,
        semantic_types=["*"],
        supported_media_types=["text/html"],
    )
    [processor] = registry.get_ingest_processors()

    # When it is registered again with another media type
    await ask(
        lifecycle,
        "register_plugin",
        module_path=PROCESSOR,
        supported_media_types=["Text/Plain"],
    )

    # Then it receives that one, and still every semantic type
    assert registry.get_media_types(processor) == ["text/plain"]
    assert registry.get_processors_for_semantic_types([]) == [processor]


class PricedProcessor(SampleIngestProcessor, IngestObserver):
    """Processes documents, hears events and needs a setting."""

    def __init__(self, *, currency: str) -> None:
        super().__init__()
        self.currency = currency


PRICED_PROCESSOR = f"{__name__}.PricedProcessor"


async def test_new_types_leave_the_other_settings_alone(
    lifecycle: LifecyclePlugin, storage: Storage
) -> None:
    # Given a plugin with a config and an event filter
    settings: dict[str, Any] = {
        "module_path": PRICED_PROCESSOR,
        "config": {"currency": "EUR"},
        "event_filter": {"plugins": ["markdown_plugin"]},
    }
    await ask(lifecycle, "register_plugin", **settings, semantic_types=["designs"])

    # When it is registered again with other types
    await ask(lifecycle, "register_plugin", **settings, semantic_types=["notes"])

    # Then it starts with the same config and filter the next time
    [record] = await storage.enabled_plugins()
    assert record.config == settings["config"]
    assert record.event_filter == settings["event_filter"]
    assert record.semantic_types == ["notes"]


async def test_new_types_come_with_no_other_change(
    lifecycle: LifecyclePlugin, storage: Storage
) -> None:
    # Given a plugin without an event filter
    await ask(
        lifecycle,
        "register_plugin",
        module_path=PRICED_PROCESSOR,
        config={"currency": "EUR"},
        semantic_types=["designs"],
    )

    # When it is registered with new types, an empty filter and another config
    with pytest.raises(ValueError, match="its config and event_filter, unregister"):
        await ask(
            lifecycle,
            "register_plugin",
            module_path=PRICED_PROCESSOR,
            config={"currency": "USD"},
            event_filter={},
            semantic_types=["*"],
        )

    # Then nothing changes
    [record] = await storage.enabled_plugins()
    assert record.semantic_types == ["designs"]


async def test_new_types_keep_an_old_empty_list_of_media_types_harmless(
    lifecycle: LifecyclePlugin, registry: PluginRegistry, storage: Storage
) -> None:
    # Given a processor stored when an empty list of media types meant all of them
    await storage.save_plugin(
        PluginRecord(
            name="sample_ingest_processor",
            plugin_type="ingest_processor",
            module_path=PROCESSOR,
            semantic_types=["designs"],
            supported_media_types=[],
        )
    )
    await load_persisted_plugins(storage, registry)
    [processor] = registry.get_ingest_processors()

    # When it is given another semantic type
    await ask(
        lifecycle, "register_plugin", module_path=PROCESSOR, semantic_types=["notes"]
    )

    # Then it still receives every media type
    assert registry.get_media_types(processor) is None


@pytest.mark.parametrize(
    ("again", "error"),
    [
        ({}, "already registered.$"),
        ({"semantic_types": ["designs"]}, "already registered.$"),
        (
            {"semantic_types": ["notes"], "event_filter": {"plugins": ["markdown"]}},
            "is not an observer",
        ),
    ],
)
async def test_registering_again_without_new_types_fails(
    lifecycle: LifecyclePlugin,
    storage: Storage,
    again: dict[str, Any],
    error: str,
) -> None:
    """AC-007: Duplicate Registration Errors"""
    # Given a registered processor
    first = {"module_path": PROCESSOR, "semantic_types": ["designs"]}
    await ask(lifecycle, "register_plugin", **first)

    # When it is registered again with nothing that can change
    with pytest.raises(ValueError, match=error):
        await ask(lifecycle, "register_plugin", **{**first, **again})

    # Then it is registered as before
    [record] = await storage.enabled_plugins()
    assert record.semantic_types == ["designs"]


async def test_registering_an_observer_again_does_not_change_its_filter(
    lifecycle: LifecyclePlugin, storage: Storage
) -> None:
    # Given an observer with a filter
    first = {"plugins": ["markdown"]}
    await ask(lifecycle, "register_plugin", module_path=OBSERVER, event_filter=first)

    # When it is registered again with another one
    other = {"plugins": ["journal"]}
    with pytest.raises(ValueError, match="To change its event_filter, unregister it"):
        await ask(
            lifecycle, "register_plugin", module_path=OBSERVER, event_filter=other
        )

    # Then it keeps the first
    [record] = await storage.enabled_plugins()
    assert record.event_filter == first


async def test_a_built_in_plugin_takes_no_new_types(
    lifecycle: LifecyclePlugin, registry: PluginRegistry, storage: Storage
) -> None:
    # Given a processor that Team Mind itself registered, as it does with Markdown
    registry.register(SampleIngestProcessor(), semantic_types=["designs"])

    # When it is registered with other types
    with pytest.raises(ValueError, match="already registered"):
        await ask(
            lifecycle,
            "register_plugin",
            module_path=PROCESSOR,
            semantic_types=["notes"],
        )

    # Then nothing is saved that would load it twice at the next start
    assert await storage.enabled_plugins() == []


# --- STORY-005: Plugin Loader & Startup Recovery ---


@pytest.mark.usefixtures("markdown")
async def test_enabled_plugins_are_loaded_next_to_the_core_ones(
    registry: PluginRegistry, storage: Storage
) -> None:
    """
    AC-001: Enabled Plugins Loaded on Startup
    AC-005: Core Plugins Unaffected
    """
    # Given a core plugin, and two that were added before the last stop
    await save_plugin(storage, "sample_tool", "tool_provider", TOOL_PLUGIN)
    await save_plugin(storage, "sample_observer", "ingest_observer", OBSERVER)

    # When the added ones are loaded
    loaded = await load_persisted_plugins(storage, registry)

    # Then both are there, and so is the core one
    assert loaded == 2
    assert tool_names(registry) == ["semantic_search", "sample_action"]
    [observer] = registry.get_ingest_observers()
    assert isinstance(observer, SampleObserverPlugin)


async def test_a_disabled_plugin_is_not_loaded(
    registry: PluginRegistry, storage: Storage
) -> None:
    """AC-002: Disabled Plugins Not Loaded"""
    # Given a disabled plugin
    await save_plugin(storage, "sample_tool", "tool_provider", TOOL_PLUGIN)
    await storage.disable_plugin("sample_tool")

    # When the plugins are loaded, then it isn't among them
    assert await load_persisted_plugins(storage, registry) == 0
    assert tool_names(registry) == []


async def test_a_plugin_that_cannot_be_loaded_does_not_stop_the_others(
    registry: PluginRegistry,
    storage: Storage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-003: Failed Load Logged Not Fatal"""
    # Given a plugin whose module is gone, and one that is fine
    await save_plugin(storage, "bad_plugin", "tool_provider", "nonexistent.BadPlugin")
    await save_plugin(storage, "sample_tool", "tool_provider", TOOL_PLUGIN)

    # When the plugins are loaded
    loaded = await load_persisted_plugins(storage, registry)

    # Then the second one is there, and the log names the first
    assert loaded == 1
    assert tool_names(registry) == ["sample_action"]
    assert "Failed to load plugin 'bad_plugin'" in caplog.text


class PickyPlugin(StandInProcessor, IngestObserver):
    """Declares both the files that it reads and the events that it hears."""

    def __init__(self) -> None:
        super().__init__("picky", media_types=["text/markdown"])

    @property
    def event_filter(self) -> EventFilter:
        return EventFilter(plugins=["markdown_plugin"])


def test_registration_options_replace_what_a_plugin_declares(
    registry: PluginRegistry,
) -> None:
    # Given a plugin registered with options of its own
    plugin = PickyPlugin()
    given = EventFilter(record_types=["note"])
    registry.register(
        plugin, supported_media_types=["Text/HTML; charset=utf-8"], event_filter=given
    )

    # Then those count
    assert registry.get_media_types(plugin) == ["text/html"]
    assert registry.get_event_filter(plugin) == given

    # When it is registered again without them, then what it declares counts
    registry.unregister("picky")
    registry.register(plugin)
    assert registry.get_media_types(plugin) == ["text/markdown"]
    assert registry.get_event_filter(plugin) == plugin.event_filter


DECLARED = EventFilter(plugins=["markdown_plugin"])


@pytest.mark.parametrize(
    ("stored", "heard"),
    [
        (None, DECLARED),
        ({}, EventFilter()),
        ({"semantic_types": ["recipes"]}, EventFilter(semantic_types=["recipes"])),
        (
            {"plugins": ["java_plugin"], "record_types": ["code_sig"]},
            EventFilter(plugins=["java_plugin"], record_types=["code_sig"]),
        ),
        # Stored by earlier versions, which accepted any field.
        ({"doctypes": ["note"]}, EventFilter(record_types=["note"])),
        ({"plugins": None, "record_types": ["n"]}, EventFilter(record_types=["n"])),
        ({"record_type": ["note"]}, DECLARED),
        ({"record_types": "notebook"}, DECLARED),
    ],
)
async def test_a_stored_event_filter_never_lets_more_through_than_it_says(
    registry: PluginRegistry,
    storage: Storage,
    stored: dict[str, Any] | None,
    heard: EventFilter,
) -> None:
    """AC-004: Event Filters Restored"""
    # Given a stored observer that declares a filter too
    await storage.save_plugin(
        PluginRecord(
            name="picky",
            plugin_type="ingest_processor,ingest_observer",
            module_path=f"{__name__}.PickyPlugin",
            event_filter=stored,
            supported_media_types=[],
        )
    )

    # When the plugins are loaded
    await load_persisted_plugins(storage, registry)

    # Then the stored filter counts if it can be understood
    [observer] = registry.get_ingest_observers()
    assert registry.get_event_filter(observer) == heard

    # And an empty list of file types, which had no effect, still has none
    [processor] = registry.get_ingest_processors()
    assert registry.get_media_types(processor) == ["text/markdown"]


async def test_list_plugins_shows_the_filter_in_effect(
    registry: PluginRegistry, storage: Storage
) -> None:
    # Given an observer registered with a filter
    registry.register(
        SampleObserverPlugin(), event_filter=EventFilter(semantic_types=["recipes"])
    )

    # When the plugins are listed, then it is shown
    [listed] = await ask(LifecyclePlugin(registry, storage), "list_plugins")
    assert listed["event_filter"] == {
        "plugins": None,
        "record_types": None,
        "semantic_types": ["recipes"],
    }


class ReadingToolPlugin(SampleToolPlugin, IngestProcessor):
    """Has a tool and processes documents, as the Markdown plugin does."""


@pytest.mark.parametrize(
    ("plugin", "semantic_types", "status"),
    [
        (SampleToolPlugin(), None, {"enabled": True}),
        (SampleObserverPlugin(), None, {"enabled": True}),
        (
            SampleIngestProcessor(),
            ["designs"],
            {"enabled": True, "semantic_types": ["designs"]},
        ),
        (SampleIngestProcessor(), None, {"enabled": False, "semantic_types": []}),
        (ReadingToolPlugin(), None, {"enabled": False, "semantic_types": []}),
    ],
)
async def test_list_plugins_says_what_is_enabled(
    registry: PluginRegistry,
    storage: Storage,
    plugin: ToolProvider | IngestProcessor | IngestObserver,
    semantic_types: list[str] | None,
    status: dict[str, Any],
) -> None:
    """AC-005: the roster has each plugin's name, type, enabled status and tools"""
    # Given a registered plugin
    registry.register(plugin, semantic_types=semantic_types)

    # When the plugins are listed
    [listed] = await ask(LifecyclePlugin(registry, storage), "list_plugins")

    # Then a processor that receives nothing isn't enabled, and all others are
    assert listed.pop("event_filter", None) is None
    assert listed == {
        "name": plugin.name,
        "plugin_type": plugin_type(plugin),
        "tools": tool_names(registry),
        **status,
        "source": "runtime",
    }


class WithOnlyAName:
    """Loads, but offers nothing that Team Mind could use."""

    name = "only_a_name"


async def test_a_plugin_that_can_do_nothing_is_of_an_unknown_type(
    lifecycle: LifecyclePlugin,
) -> None:
    # When a class that is none of the kinds of plugin is registered
    registered = await ask(
        lifecycle, "register_plugin", module_path=f"{__name__}.WithOnlyAName"
    )

    # Then the answer says that its type is unknown
    assert registered["plugin_type"] == "unknown"


def test_a_plugin_that_names_a_tool_twice_is_refused(registry: PluginRegistry) -> None:
    # Given a plugin that offers two tools with one name
    doubled = StandInToolProvider(tools=["sample_action", "sample_action"])

    # When it is registered, then it is refused and nothing of it stays
    with pytest.raises(ValueError, match="sample_action is declared twice"):
        registry.register(doubled)
    assert registry.get_all_tools() == []
    assert registry.get_plugin_for_tool("sample_action") is None


class Configured:
    """Keeps what its constructor was given, as the classes below do."""

    given: dict[str, object]

    def __init__(self, colour: str = "red") -> None:
        self.given = {"colour": colour}


class StoringAndConfigured(Configured):
    def __init__(self, storage: Storage, colour: str = "red") -> None:
        self.given = {"storage": storage, "colour": colour}


class StoringUnderAnotherName(Configured):
    def __init__(self, tenants: Storage, colour: str = "red") -> None:
        self.given = {"tenants": tenants, "colour": colour}


class PassingEverythingOn(StoringAndConfigured):
    def __init__(self, **options: Any) -> None:
        super().__init__(**options)


class PassingEverythingOnWithoutStorage(Configured):
    def __init__(self, *anything: Any, **options: Any) -> None:
        super().__init__(*anything, **options)


class PassingTheRestOn(StoringAndConfigured):
    def __init__(self, colour: str = "green", **rest: Any) -> None:
        super().__init__(colour=colour, **rest)


class WithARequiredSetting(Configured):
    def __init__(self, *, colour: str) -> None:
        self.given = {"colour": colour}


class WithAnOptionalSetting(Configured):
    def __init__(self, path: str = "log.txt", colour: str = "red") -> None:
        self.given = {"path": path, "colour": colour}


class Broken:
    def __init__(self, storage: Storage) -> None:
        raise TypeError(f"a mistake in the plugin with {storage}")


@pytest.mark.parametrize(
    ("plugin", "storage_name"),
    [
        (Configured, None),
        (StoringAndConfigured, "storage"),
        (StoringUnderAnotherName, "tenants"),
        (PassingEverythingOn, "storage"),
        (PassingEverythingOnWithoutStorage, None),
        (PassingTheRestOn, "storage"),
        (WithARequiredSetting, None),
    ],
)
def test_a_plugin_gets_its_config_and_the_storage_it_takes(
    storage: Storage, plugin: type[Configured], storage_name: str | None
) -> None:
    # Given a plugin class that takes a setting, and perhaps the storage
    # When it is loaded with a config
    loaded = load_plugin(
        f"{__name__}.{plugin.__name__}", storage=storage, config={"colour": "blue"}
    )

    # Then it gets both
    expected = {storage_name: storage} if storage_name else {}
    assert isinstance(loaded, Configured)
    assert loaded.given == {**expected, "colour": "blue"}


@pytest.mark.parametrize("config", [None, {}, {"colour": "red"}])
def test_the_storage_does_not_take_the_place_of_a_setting(
    storage: Storage, config: dict[str, str] | None
) -> None:
    # Given a plugin class that doesn't take the storage
    # When it is loaded without its first setting
    loaded = load_plugin(
        f"{__name__}.WithAnOptionalSetting", storage=storage, config=config
    )

    # Then that has its usual value
    assert isinstance(loaded, Configured)
    assert loaded.given == {"path": "log.txt", "colour": "red"}


@pytest.mark.parametrize(
    ("config", "name"), [({"size": 3}, "size"), ({"storage": "elsewhere"}, "storage")]
)
def test_a_config_that_does_not_fit_is_refused(
    storage: Storage, config: dict[str, object], name: str
) -> None:
    # Given a plugin class that takes the storage and a colour
    # When it is loaded with anything else, then the caller is told what
    with pytest.raises(ValueError, match=f"'{name}'"):
        load_plugin(f"{__name__}.StoringAndConfigured", storage=storage, config=config)


def test_a_missing_setting_is_named(storage: Storage) -> None:
    # Given a plugin class that needs a setting
    # When it is loaded without a config, then the caller is told what is missing
    with pytest.raises(ValueError, match=r"missing .* 'colour'"):
        load_plugin(f"{__name__}.WithARequiredSetting", storage=storage)


def test_a_mistake_in_a_plugin_is_not_hidden(storage: Storage) -> None:
    # Given a plugin whose constructor fails
    # When it is loaded, then its own error comes through
    with pytest.raises(TypeError, match="a mistake in the plugin"):
        load_plugin(f"{__name__}.Broken", storage=storage)
