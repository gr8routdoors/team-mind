"""
SPEC-002 / STORY-005: Doctype Discovery MCP Tool
SPEC-012 / STORY-004: Discovery of Submittable Contracts
"""

import pytest
from stand_ins import StandInProcessor, StandInToolProvider, open_record_type
from tool_calls import ask

from team_mind_mcp.discovery import DoctypeDiscoveryPlugin
from team_mind_mcp.server import PluginRegistry, RecordTypeSpec


@pytest.fixture
def discovery(registry: PluginRegistry) -> DoctypeDiscoveryPlugin:
    """The plugin that lists the record types of every plugin in ``registry``."""
    return DoctypeDiscoveryPlugin(registry)


def test_the_tool_is_offered(
    registry: PluginRegistry, discovery: DoctypeDiscoveryPlugin
) -> None:
    """
    SPEC-002 AC-001: Tool Registered
    """
    # Given the discovery plugin is registered
    registry.register(discovery)

    # When a client asks for the tools, then the tool and its filters are described
    [tool] = registry.get_all_tools()
    assert tool.name == "list_record_types"
    assert tool.description
    assert list(tool.inputSchema["properties"]) == ["plugins", "record_types"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filters", "listed"),
    [
        pytest.param(
            {},
            [
                "alpha type_a",
                "alpha type_b",
                "beta type_a",
                "beta type_c",
                "gamma type_d",
            ],
            id="AC-002 all",
        ),
        pytest.param(
            {"plugins": ["alpha"]},
            ["alpha type_a", "alpha type_b"],
            id="AC-003 one plugin",
        ),
        pytest.param(
            {"plugins": ["alpha", "gamma"]},
            ["alpha type_a", "alpha type_b", "gamma type_d"],
            id="AC-004 several plugins",
        ),
        pytest.param(
            {"record_types": ["type_a", "type_b"]},
            ["alpha type_a", "alpha type_b", "beta type_a"],
            id="AC-005 by name",
        ),
        pytest.param(
            {"plugins": ["alpha"], "record_types": ["type_a"]},
            ["alpha type_a"],
            id="AC-006 both",
        ),
        pytest.param({"plugins": []}, [], id="no plugin"),
        pytest.param({"record_types": []}, [], id="no name"),
    ],
)
async def test_the_filters_choose_what_is_listed(
    registry: PluginRegistry,
    discovery: DoctypeDiscoveryPlugin,
    filters: dict[str, list[str]],
    listed: list[str],
) -> None:
    """
    SPEC-002 AC-002: Returns All Doctypes
    SPEC-002 AC-003: Filter by Single Plugin
    SPEC-002 AC-004: Filter by Multiple Plugins
    SPEC-002 AC-005: Filter by Doctype Names
    SPEC-002 AC-006: Combined Plugin and Doctype Filters
    SPEC-012 AC-003: Existing Filters Still Work
    """
    # Given three plugins, two of which declare a type of the same name
    alpha = [open_record_type("type_a"), open_record_type("type_b", submittable=True)]
    beta = [open_record_type("type_a"), open_record_type("type_c")]
    registry.register(StandInToolProvider("alpha", record_types=alpha))
    registry.register(StandInProcessor("beta", record_types=beta))
    registry.register(
        StandInToolProvider("gamma", record_types=[open_record_type("type_d")])
    )

    # When the types are listed, then only those that pass every filter are there
    found = await ask(discovery, "list_record_types", **filters)
    assert [f"{entry['plugin']} {entry['name']}" for entry in found] == listed


@pytest.mark.asyncio
async def test_an_entry_tells_what_a_caller_can_submit(
    registry: PluginRegistry, discovery: DoctypeDiscoveryPlugin
) -> None:
    """
    SPEC-002 AC-007: Response Structure
    SPEC-012 AC-001: Submittable Record Type Exposes Its Schema
    SPEC-012 AC-002: Submittable Flag Distinguishes Pushable Types
    """
    # Given a record type that callers can submit, and one that they can't
    schema = {"type": "object", "properties": {"title": {"type": "string"}}}
    profile = RecordTypeSpec(
        "service_profile", "A profile of a service", schema, submittable=True
    )
    scratch = open_record_type("scratch_note", "A note of its own")
    registry.register(StandInToolProvider("catalog", record_types=[profile, scratch]))

    # When the types are listed, then each comes with its schema, and says which it is
    assert await ask(discovery, "list_record_types") == [
        {
            "plugin": "catalog",
            "name": "service_profile",
            "description": "A profile of a service",
            "schema": schema,
            "submittable": True,
        },
        {
            "plugin": "catalog",
            "name": "scratch_note",
            "description": "A note of its own",
            "schema": {"type": "object"},
            "submittable": False,
        },
    ]


@pytest.mark.asyncio
async def test_without_record_types_the_list_is_empty(
    registry: PluginRegistry, discovery: DoctypeDiscoveryPlugin
) -> None:
    """
    SPEC-002 AC-008: No Doctypes Registered
    """
    # Given a plugin that declares no record types
    registry.register(StandInToolProvider("alpha"))

    # When the types are listed, then there are none
    assert await ask(discovery, "list_record_types") == []
