"""
SPEC-006 / STORY-003: Plugin State Persistence Table
SPEC-006 / STORY-004: Dynamic Registration MCP Tools
SPEC-006 / STORY-005: Plugin Loader & Startup Recovery

NOTE: Plugin registry (registered_plugins table) moved to TenantStorageManager /
system.sqlite per SPEC-010 / STORY-001. Tests updated accordingly.
"""

import json
import sqlite3
import pytest
from team_mind_mcp import test_plugins as sample_plugins
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.server import (
    ToolProvider,
    EventFilter,
    IngestObserver,
    IngestProcessor,
    PluginRegistry,
)
from team_mind_mcp.lifecycle import (
    LifecyclePlugin,
    PluginLoader,
    load_persisted_plugins,
)
from mcp.types import TextContent


# --- Test plugins (importable by module path) ---
# These are defined here so PluginLoader can import them via
# "team_mind_mcp.test_plugins.SampleToolPlugin" etc.


class SampleToolPlugin(ToolProvider):
    @property
    def name(self) -> str:
        return "sample_tool"

    def get_tools(self):
        from mcp.types import Tool

        return [
            Tool(
                name="sample_action",
                description="A sample action.",
                inputSchema={"type": "object", "properties": {}},
            )
        ]

    async def call_tool(self, name, arguments):
        return [TextContent(type="text", text="ok")]


class SampleObserverPlugin(IngestObserver):
    @property
    def name(self) -> str:
        return "sample_observer"


# --- STORY-003: Plugin State Persistence Table ---


def test_registered_plugins_table_created(tmp_path):
    """AC-001: Table Created on Initialize — now in system.sqlite via TenantStorageManager"""
    base = str(tmp_path / "mind")
    mgr = TenantStorageManager(base)
    mgr.initialize()

    import os
    system_db = os.path.join(base, "system.sqlite")
    with sqlite3.connect(system_db) as conn:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='registered_plugins'"
        )
        assert cursor.fetchone() is not None
    mgr.close()


def test_save_plugin_record(tmp_path):
    """AC-002: Save Plugin Record"""
    base = str(tmp_path / "mind")
    mgr = TenantStorageManager(base)
    mgr.initialize()

    mgr.save_plugin_record(
        plugin_name="test_plugin",
        plugin_type="tool_provider",
        module_path="my_plugins.TestPlugin",
        config={"key": "value"},
        event_filter_json={"plugins": ["a"], "doctypes": ["b"]},
    )

    records = mgr.get_enabled_plugin_records()
    assert len(records) == 1
    assert records[0]["plugin_name"] == "test_plugin"
    assert records[0]["module_path"] == "my_plugins.TestPlugin"
    assert records[0]["config"] == {"key": "value"}
    assert records[0]["event_filter"] == {"plugins": ["a"], "doctypes": ["b"]}
    mgr.close()


def test_retrieve_enabled_plugins(tmp_path):
    """AC-003: Retrieve Enabled Plugins"""
    base = str(tmp_path / "mind")
    mgr = TenantStorageManager(base)
    mgr.initialize()

    mgr.save_plugin_record("p1", "tool_provider", "mod.P1")
    mgr.save_plugin_record("p2", "ingest_processor", "mod.P2")
    mgr.save_plugin_record("p3", "ingest_observer", "mod.P3")

    # Disable one
    mgr.disable_plugin_record("p3")

    records = mgr.get_enabled_plugin_records()
    assert len(records) == 2
    names = [r["plugin_name"] for r in records]
    assert "p3" not in names
    mgr.close()


def test_disable_plugin(tmp_path):
    """AC-004: Disable Plugin"""
    base = str(tmp_path / "mind")
    mgr = TenantStorageManager(base)
    mgr.initialize()

    mgr.save_plugin_record("p1", "tool_provider", "mod.P1")
    result = mgr.disable_plugin_record("p1")
    assert result is True

    # Still exists but not enabled
    enabled = mgr.get_enabled_plugin_records()
    assert len(enabled) == 0

    with mgr._system_conn:
        row = mgr._system_conn.execute(
            "SELECT enabled FROM registered_plugins WHERE plugin_name = 'p1'"
        ).fetchone()
    assert row[0] == 0
    mgr.close()


def test_delete_plugin_record(tmp_path):
    """AC-005: Delete Plugin Record"""
    base = str(tmp_path / "mind")
    mgr = TenantStorageManager(base)
    mgr.initialize()

    mgr.save_plugin_record("p1", "tool_provider", "mod.P1")
    result = mgr.delete_plugin_record("p1")
    assert result is True

    # Neither enabled nor disabled: the record is gone
    [(left,)] = mgr._system_conn.execute("SELECT count(*) FROM registered_plugins")
    assert left == 0
    mgr.close()


def test_event_filter_round_trip(tmp_path):
    """AC-006: Event Filter Serialized as JSON"""
    base = str(tmp_path / "mind")
    mgr = TenantStorageManager(base)
    mgr.initialize()

    ef = {"plugins": ["java_plugin"], "doctypes": ["code_signature"]}
    mgr.save_plugin_record("p1", "ingest_observer", "mod.P1", event_filter_json=ef)

    records = mgr.get_enabled_plugin_records()
    assert records[0]["event_filter"] == ef
    mgr.close()


# --- STORY-004: Dynamic Registration MCP Tools ---


def test_lifecycle_tools_registered(tmp_path):
    """AC-001: Tools Registered"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    registry = PluginRegistry()
    plugin = LifecyclePlugin(registry, storage)
    registry.register(plugin)

    tools = registry.get_all_tools()
    tool_names = [t.name for t in tools]
    assert "register_plugin" in tool_names
    assert "unregister_plugin" in tool_names
    assert "list_plugins" in tool_names
    storage.close()


@pytest.mark.asyncio
async def test_register_plugin_successfully(tmp_path):
    """AC-002: Register Plugin Successfully"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    registry = PluginRegistry()
    lifecycle = LifecyclePlugin(registry, storage)
    registry.register(lifecycle)

    response = await lifecycle.call_tool(
        "register_plugin",
        {"module_path": "team_mind_mcp.test_plugins.SampleToolPlugin"},
    )
    result = json.loads(response[0].text)

    assert result["status"] == "registered"
    assert result["plugin_name"] == "sample_tool"
    assert "sample_action" in result["tools_registered"]
    storage.close()


@pytest.mark.asyncio
async def test_registered_plugin_tools_visible(tmp_path):
    """AC-003: Registered Plugin Tools Visible"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    registry = PluginRegistry()
    lifecycle = LifecyclePlugin(registry, storage)
    registry.register(lifecycle)

    await lifecycle.call_tool(
        "register_plugin",
        {"module_path": "team_mind_mcp.test_plugins.SampleToolPlugin"},
    )

    tools = registry.get_all_tools()
    tool_names = [t.name for t in tools]
    assert "sample_action" in tool_names
    storage.close()


@pytest.mark.asyncio
async def test_unregister_plugin_removes_tools(tmp_path):
    """AC-004: Unregister Plugin Removes Tools"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    registry = PluginRegistry()
    lifecycle = LifecyclePlugin(registry, storage)
    registry.register(lifecycle)

    await lifecycle.call_tool(
        "register_plugin",
        {"module_path": "team_mind_mcp.test_plugins.SampleToolPlugin"},
    )

    response = await lifecycle.call_tool(
        "unregister_plugin", {"plugin_name": "sample_tool"}
    )
    result = json.loads(response[0].text)

    assert result["status"] == "unregistered"
    assert "sample_action" in result["tools_removed"]

    tools = registry.get_all_tools()
    tool_names = [t.name for t in tools]
    assert "sample_action" not in tool_names
    storage.close()


@pytest.mark.asyncio
async def test_list_plugins(tmp_path):
    """AC-005: List Plugins Returns Roster"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    registry = PluginRegistry()
    lifecycle = LifecyclePlugin(registry, storage)
    registry.register(lifecycle)

    await lifecycle.call_tool(
        "register_plugin",
        {"module_path": "team_mind_mcp.test_plugins.SampleToolPlugin"},
    )

    response = await lifecycle.call_tool("list_plugins", {})
    result = json.loads(response[0].text)

    names = [p["name"] for p in result]
    assert "lifecycle_plugin" in names
    assert "sample_tool" in names
    storage.close()


@pytest.mark.asyncio
async def test_invalid_module_path_errors(tmp_path):
    """AC-006: Invalid Module Path Errors"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    registry = PluginRegistry()
    lifecycle = LifecyclePlugin(registry, storage)

    with pytest.raises(ValueError, match="Could not import module"):
        await lifecycle.call_tool(
            "register_plugin",
            {"module_path": "nonexistent.module.Plugin"},
        )
    storage.close()


@pytest.mark.asyncio
async def test_duplicate_registration_errors(tmp_path):
    """AC-007: Duplicate Registration Errors"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    registry = PluginRegistry()
    lifecycle = LifecyclePlugin(registry, storage)
    registry.register(lifecycle)

    await lifecycle.call_tool(
        "register_plugin",
        {"module_path": "team_mind_mcp.test_plugins.SampleToolPlugin"},
    )

    with pytest.raises(ValueError, match="already registered"):
        await lifecycle.call_tool(
            "register_plugin",
            {"module_path": "team_mind_mcp.test_plugins.SampleToolPlugin"},
        )
    storage.close()


@pytest.fixture
def lifecycle(tmp_path):
    """The lifecycle plugin of a running Team Mind with no other plugin."""
    storage = TenantStorageManager(str(tmp_path / "mind"))
    storage.initialize()
    registry = PluginRegistry()
    plugin = LifecyclePlugin(registry, storage)
    registry.register(plugin)
    yield plugin
    storage.close()


_PROCESSOR = "team_mind_mcp.test_plugins.SampleIngestProcessor"


@pytest.mark.asyncio
async def test_registering_again_changes_only_the_types_given(lifecycle):
    """SPEC-008 STORY-003 AC-004: other semantic types need no new installation"""
    # Given a processor with a semantic type and a media type
    await lifecycle.call_tool(
        "register_plugin",
        {
            "module_path": _PROCESSOR,
            "semantic_types": ["designs"],
            "supported_media_types": ["text/html"],
        },
    )
    [processor] = lifecycle.registry.get_ingest_processors()

    # When it is registered again with one more semantic type
    [answer] = await lifecycle.call_tool(
        "register_plugin",
        {"module_path": _PROCESSOR, "semantic_types": ["designs", "notes"]},
    )

    # Then the same processor receives that type too, now and after a restart
    assert json.loads(answer.text) == {
        "status": "updated",
        "plugin_name": processor.name,
        "semantic_types": ["designs", "notes"],
        "supported_media_types": ["text/html"],
    }
    registry = lifecycle.registry
    assert registry.get_processors_for_semantic_types(["notes"]) == [processor]
    assert registry.get_media_types(processor) == ["text/html"]
    [record] = lifecycle.storage.get_enabled_plugin_records()
    assert record["semantic_types"] == ["designs", "notes"]
    assert record["supported_media_types"] == ["text/html"]


@pytest.mark.asyncio
async def test_registering_again_changes_the_media_types(lifecycle):
    # Given a processor that receives web pages
    await lifecycle.call_tool(
        "register_plugin",
        {
            "module_path": _PROCESSOR,
            "semantic_types": ["*"],
            "supported_media_types": ["text/html"],
        },
    )
    [processor] = lifecycle.registry.get_ingest_processors()

    # When it is registered again with another media type
    await lifecycle.call_tool(
        "register_plugin",
        {"module_path": _PROCESSOR, "supported_media_types": ["Text/Plain"]},
    )

    # Then it receives that one, and still every semantic type
    assert lifecycle.registry.get_media_types(processor) == ["text/plain"]
    assert lifecycle.registry.get_processors_for_semantic_types([]) == [processor]


class PricedProcessor(sample_plugins.SampleIngestProcessor, IngestObserver):
    """Processes documents, hears events and needs a setting."""

    def __init__(self, *, currency):
        self.currency = currency


@pytest.mark.asyncio
async def test_new_types_leave_the_other_settings_alone(lifecycle):
    # Given a plugin with a config and an event filter
    settings = {
        "module_path": f"{__name__}.PricedProcessor",
        "config": {"currency": "EUR"},
        "event_filter": {"plugins": ["markdown_plugin"]},
    }
    first = {**settings, "semantic_types": ["designs"]}
    await lifecycle.call_tool("register_plugin", first)

    # When it is registered again with other types
    again = {**settings, "semantic_types": ["notes"]}
    await lifecycle.call_tool("register_plugin", again)

    # Then it starts with the same config and filter the next time
    [record] = lifecycle.storage.get_enabled_plugin_records()
    assert record["config"] == settings["config"]
    assert record["event_filter"] == settings["event_filter"]
    assert record["semantic_types"] == ["notes"]


@pytest.mark.asyncio
async def test_new_types_come_with_no_other_change(lifecycle):
    # Given a plugin without an event filter
    first = {
        "module_path": f"{__name__}.PricedProcessor",
        "config": {"currency": "EUR"},
        "semantic_types": ["designs"],
    }
    await lifecycle.call_tool("register_plugin", first)

    # When it is registered with new types, an empty filter and another config
    again = {"config": {"currency": "USD"}, "event_filter": {}, "semantic_types": ["*"]}
    with pytest.raises(ValueError, match="its config and event_filter, unregister"):
        await lifecycle.call_tool("register_plugin", {**first, **again})

    # Then nothing changes
    [record] = lifecycle.storage.get_enabled_plugin_records()
    assert record["semantic_types"] == ["designs"]


@pytest.mark.asyncio
async def test_new_types_keep_an_old_empty_list_of_media_types_harmless(lifecycle):
    # Given a processor stored when an empty list of media types meant all of them
    lifecycle.storage.save_plugin_record(
        plugin_name="sample_ingest_processor",
        plugin_type="ingest_processor",
        module_path=_PROCESSOR,
        semantic_types=["designs"],
        supported_media_types=[],
    )
    load_persisted_plugins(lifecycle.storage, lifecycle.registry)
    [processor] = lifecycle.registry.get_ingest_processors()

    # When it is given another semantic type
    await lifecycle.call_tool(
        "register_plugin", {"module_path": _PROCESSOR, "semantic_types": ["notes"]}
    )

    # Then it still receives every media type
    assert lifecycle.registry.get_media_types(processor) is None


@pytest.mark.asyncio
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
async def test_registering_again_without_new_types_fails(lifecycle, again, error):
    """SPEC-006 STORY-004 AC-007: a duplicate registration is an error"""
    # Given a registered processor
    first = {"module_path": _PROCESSOR, "semantic_types": ["designs"]}
    await lifecycle.call_tool("register_plugin", first)

    # When it is registered again with nothing that can change
    with pytest.raises(ValueError, match=error):
        await lifecycle.call_tool("register_plugin", {**first, **again})

    # Then it is registered as before
    [record] = lifecycle.storage.get_enabled_plugin_records()
    assert record["semantic_types"] == ["designs"]


@pytest.mark.asyncio
async def test_registering_an_observer_again_does_not_change_its_filter(lifecycle):
    # Given an observer with a filter
    observer = {"module_path": "team_mind_mcp.test_plugins.SampleObserverPlugin"}
    given = {"event_filter": {"plugins": ["markdown"]}}
    await lifecycle.call_tool("register_plugin", {**observer, **given})

    # When it is registered again with another one
    other = {"event_filter": {"plugins": ["journal"]}}
    with pytest.raises(ValueError, match="To change its event_filter, unregister it"):
        await lifecycle.call_tool("register_plugin", {**observer, **other})

    # Then it keeps the first
    [record] = lifecycle.storage.get_enabled_plugin_records()
    assert record["event_filter"] == given["event_filter"]


@pytest.mark.asyncio
async def test_a_built_in_plugin_takes_no_new_types(lifecycle):
    # Given a processor that Team Mind itself registered, as it does with Markdown
    built_in = sample_plugins.SampleIngestProcessor()
    lifecycle.registry.register(built_in, semantic_types=["designs"])

    # When it is registered with other types
    with pytest.raises(ValueError, match="already registered"):
        await lifecycle.call_tool(
            "register_plugin", {"module_path": _PROCESSOR, "semantic_types": ["notes"]}
        )

    # Then nothing is saved that would load it twice at the next start
    assert lifecycle.storage.get_enabled_plugin_records() == []


# --- STORY-005: Plugin Loader & Startup Recovery ---


def test_enabled_plugins_loaded_on_startup(tmp_path):
    """AC-001: Enabled Plugins Loaded on Startup"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    # Persist two plugin records
    storage.save_plugin_record(
        "sample_tool",
        "tool_provider",
        "team_mind_mcp.test_plugins.SampleToolPlugin",
    )
    storage.save_plugin_record(
        "sample_observer",
        "ingest_observer",
        "team_mind_mcp.test_plugins.SampleObserverPlugin",
    )

    registry = PluginRegistry()
    loaded = load_persisted_plugins(storage, registry)

    assert loaded == 2
    tools = registry.get_all_tools()
    assert any(t.name == "sample_action" for t in tools)
    storage.close()


def test_disabled_plugins_not_loaded(tmp_path):
    """AC-002: Disabled Plugins Not Loaded"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    storage.save_plugin_record(
        "sample_tool",
        "tool_provider",
        "team_mind_mcp.test_plugins.SampleToolPlugin",
    )
    storage.disable_plugin_record("sample_tool")

    registry = PluginRegistry()
    loaded = load_persisted_plugins(storage, registry)

    assert loaded == 0
    storage.close()


def test_failed_load_logged_not_fatal(tmp_path):
    """AC-003: Failed Load Logged Not Fatal"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    # One valid, one invalid
    storage.save_plugin_record(
        "sample_tool",
        "tool_provider",
        "team_mind_mcp.test_plugins.SampleToolPlugin",
    )
    storage.save_plugin_record(
        "bad_plugin",
        "tool_provider",
        "nonexistent.module.BadPlugin",
    )

    registry = PluginRegistry()
    loaded = load_persisted_plugins(storage, registry)

    # Valid one loaded, bad one skipped
    assert loaded == 1
    tools = registry.get_all_tools()
    assert any(t.name == "sample_action" for t in tools)
    storage.close()


def test_event_filters_restored(tmp_path):
    """AC-004: Event Filters Restored"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    storage.save_plugin_record(
        "sample_observer",
        "ingest_observer",
        "team_mind_mcp.test_plugins.SampleObserverPlugin",
        event_filter_json={"plugins": ["java_plugin"], "record_types": ["code_sig"]},
    )

    registry = PluginRegistry()
    load_persisted_plugins(storage, registry)

    observers = registry.get_ingest_observers()
    assert len(observers) == 1
    ef = registry.get_event_filter(observers[0])
    assert ef is not None
    assert ef.plugins == ["java_plugin"]
    assert ef.record_types == ["code_sig"]
    storage.close()


def test_core_plugins_unaffected(tmp_path):
    """AC-005: Core Plugins Unaffected"""
    base = str(tmp_path / "mind")
    storage = TenantStorageManager(base)
    storage.initialize()

    # Register a "core" plugin first
    from team_mind_mcp.markdown import MarkdownPlugin

    registry = PluginRegistry()
    core_plugin = MarkdownPlugin(storage)
    registry.register(core_plugin)

    # Persist a dynamic plugin
    storage.save_plugin_record(
        "sample_tool",
        "tool_provider",
        "team_mind_mcp.test_plugins.SampleToolPlugin",
    )

    loaded = load_persisted_plugins(storage, registry)
    assert loaded == 1

    # Core plugin still there
    tools = registry.get_all_tools()
    tool_names = [t.name for t in tools]
    assert "semantic_search" in tool_names  # core
    assert "sample_action" in tool_names  # dynamic
    storage.close()


class PickyPlugin(IngestProcessor, IngestObserver):
    """Declares both the files that it reads and the events that it hears."""

    @property
    def name(self) -> str:
        return "picky"

    @property
    def supported_media_types(self) -> list[str]:
        return ["text/markdown"]

    @property
    def event_filter(self) -> EventFilter:
        return EventFilter(plugins=["markdown_plugin"])


def test_registration_options_replace_what_a_plugin_declares():
    # Given a plugin registered with options of its own
    registry = PluginRegistry()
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
        # Stored by earlier versions, which accepted any field.
        ({"doctypes": ["note"]}, EventFilter(record_types=["note"])),
        ({"plugins": None, "record_types": ["n"]}, EventFilter(record_types=["n"])),
        ({"record_type": ["note"]}, DECLARED),
        ({"record_types": "notebook"}, DECLARED),
    ],
)
def test_a_stored_event_filter_never_lets_more_through_than_it_says(
    tmp_path, monkeypatch, stored, heard
):
    # Given a stored observer that declares a filter too
    monkeypatch.setattr(sample_plugins, "Picky", PickyPlugin, raising=False)
    storage = TenantStorageManager(str(tmp_path / "mind"))
    storage.initialize()
    storage.save_plugin_record(
        "picky",
        "ingest_processor,ingest_observer",
        "team_mind_mcp.test_plugins.Picky",
        event_filter_json=stored,
        supported_media_types=[],
    )

    # When the plugins are loaded
    registry = PluginRegistry()
    load_persisted_plugins(storage, registry)

    # Then the stored filter counts if it can be understood
    [observer] = registry.get_ingest_observers()
    assert registry.get_event_filter(observer) == heard

    # And an empty list of file types, which had no effect, still has none
    assert registry.get_media_types(observer) == ["text/markdown"]
    storage.close()


@pytest.mark.asyncio
async def test_list_plugins_shows_the_filter_in_effect(tmp_path):
    # Given an observer registered with a filter
    registry = PluginRegistry()
    storage = TenantStorageManager(str(tmp_path / "mind"))
    lifecycle = LifecyclePlugin(registry, storage)
    observer = SampleObserverPlugin()
    registry.register(observer, event_filter=EventFilter(semantic_types=["recipes"]))

    # When the plugins are listed, then it is shown
    [answer] = await lifecycle.call_tool("list_plugins", {})
    [listed] = json.loads(answer.text)
    assert listed["event_filter"] == {
        "plugins": None,
        "record_types": None,
        "semantic_types": ["recipes"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plugin", "semantic_types", "status"),
    [
        (SampleToolPlugin(), None, {"enabled": True}),
        (SampleObserverPlugin(), None, {"enabled": True}),
        (
            sample_plugins.SampleIngestProcessor(),
            ["designs"],
            {"enabled": True, "semantic_types": ["designs"]},
        ),
        (
            sample_plugins.SampleIngestProcessor(),
            None,
            {"enabled": False, "semantic_types": []},
        ),
        (MarkdownPlugin(None), None, {"enabled": False, "semantic_types": []}),
    ],
)
async def test_list_plugins_says_what_is_enabled(
    tmp_path, plugin, semantic_types, status
):
    """AC-005: the roster has each plugin's name, type, enabled status and tools"""
    # Given a registered plugin
    registry = PluginRegistry()
    storage = TenantStorageManager(str(tmp_path / "mind"))
    registry.register(plugin, semantic_types=semantic_types)

    # When the plugins are listed
    lifecycle = LifecyclePlugin(registry, storage)
    [answer] = await lifecycle.call_tool("list_plugins", {})

    # Then a processor that receives nothing isn't enabled, and all others are
    [listed] = json.loads(answer.text)
    assert listed.pop("event_filter", None) is None
    assert listed == {
        "name": plugin.name,
        "plugin_type": PluginLoader.get_plugin_type(plugin),
        "tools": [tool.name for tool in registry.get_all_tools()],
        **status,
        "source": "runtime",
    }


def test_a_plugin_that_names_a_tool_twice_is_refused():
    # Given a plugin that offers two tools with one name
    class Doubled(SampleToolPlugin):
        def get_tools(self):
            return super().get_tools() * 2

    registry = PluginRegistry()

    # When it is registered, then it is refused and nothing of it stays
    with pytest.raises(ValueError, match="sample_action is declared twice"):
        registry.register(Doubled())
    assert registry.get_all_tools() == []
    assert registry.get_plugin_for_tool("sample_action") is None


class Configured:
    def __init__(self, colour="red"):
        self.given = {"colour": colour}


class StoringAndConfigured:
    def __init__(self, storage, colour="red"):
        self.given = {"storage": storage, "colour": colour}


class StoringUnderAnotherName:
    def __init__(self, tenants, colour="red"):
        self.given = {"tenants": tenants, "colour": colour}


class PassingEverythingOn(StoringAndConfigured):
    def __init__(self, **options):
        super().__init__(**options)


class PassingEverythingOnWithoutStorage(Configured):
    def __init__(self, *anything, **options):
        super().__init__(*anything, **options)


class PassingTheRestOn(StoringAndConfigured):
    def __init__(self, colour="green", **rest):
        super().__init__(colour=colour, **rest)


class WithARequiredSetting:
    def __init__(self, *, colour):
        self.given = {"colour": colour}


class WithAnOptionalSetting:
    def __init__(self, path="log.txt", colour="red"):
        self.given = {"path": path, "colour": colour}


class Broken:
    def __init__(self, storage=None):
        raise TypeError("a mistake in the plugin")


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
    tmp_path, plugin, storage_name
):
    # Given a plugin class that takes a setting, and perhaps the storage
    storage = TenantStorageManager(str(tmp_path / "mind"))

    # When it is loaded with a config
    loaded = PluginLoader.load(
        f"{__name__}.{plugin.__name__}", storage=storage, config={"colour": "blue"}
    )

    # Then it gets both
    expected = {storage_name: storage} if storage_name else {}
    assert loaded.given == {**expected, "colour": "blue"}


@pytest.mark.parametrize("config", [None, {}, {"colour": "red"}])
def test_the_storage_does_not_take_the_place_of_a_setting(tmp_path, config):
    # Given a plugin class that doesn't take the storage
    storage = TenantStorageManager(str(tmp_path / "mind"))

    # When it is loaded without its first setting
    loaded = PluginLoader.load(
        f"{__name__}.WithAnOptionalSetting", storage=storage, config=config
    )

    # Then that has its usual value
    assert loaded.given == {"path": "log.txt", "colour": "red"}


@pytest.mark.parametrize("config", [{"size": 3}, {"storage": "elsewhere"}])
def test_a_config_that_does_not_fit_is_refused(tmp_path, config):
    # Given a plugin class that takes the storage and a colour
    storage = TenantStorageManager(str(tmp_path / "mind"))

    # When it is loaded with anything else, then the caller is told what
    [name] = config
    with pytest.raises(ValueError, match=f"'{name}'"):
        PluginLoader.load(
            f"{__name__}.StoringAndConfigured", storage=storage, config=config
        )


def test_a_missing_setting_is_named(tmp_path):
    # Given a plugin class that needs a setting
    storage = TenantStorageManager(str(tmp_path / "mind"))

    # When it is loaded without a config, then the caller is told what is missing
    with pytest.raises(ValueError, match="missing .* 'colour'"):
        PluginLoader.load(f"{__name__}.WithARequiredSetting", storage=storage)


def test_a_mistake_in_a_plugin_is_not_hidden(tmp_path):
    # Given a plugin whose constructor fails
    storage = TenantStorageManager(str(tmp_path / "mind"))

    # When it is loaded, then its own error comes through
    with pytest.raises(TypeError, match="a mistake in the plugin"):
        PluginLoader.load(f"{__name__}.Broken", storage=storage)
