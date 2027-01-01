"""
SPEC-002 / STORY-001: Record Type Specification Model
SPEC-002 / STORY-004: Record Type Registry & Catalog
"""

import pytest
from stand_ins import StandInProcessor, StandInToolProvider, open_record_type

from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.registry import PluginRegistry


class PlainToolProvider(ToolProvider):
    """Declares nothing but its name."""

    @property
    def name(self) -> str:
        return "plain"


@pytest.fixture(autouse=True)
def plugins(registry: PluginRegistry) -> None:
    """Three plugins with five record types, of which two have the same name."""
    for plugin in (
        StandInToolProvider(
            "recipes", record_types=[open_record_type("note"), open_record_type("dish")]
        ),
        StandInProcessor("travel", record_types=[open_record_type("trip")]),
        StandInToolProvider(
            "journal", record_types=[open_record_type("note"), open_record_type("day")]
        ),
    ):
        registry.register(plugin)


def _catalog(registry: PluginRegistry) -> list[tuple[str, str]]:
    return [(spec.plugin, spec.name) for spec in registry.get_record_type_catalog()]


def test_the_catalog_has_the_record_types_of_all_plugins(
    registry: PluginRegistry,
) -> None:
    """
    STORY-001 / AC-002: Plugin Declares Record Types
    STORY-004 / AC-001: Catalog Collects Record Types on Registration
    STORY-004 / AC-002: Get All Record Types
    STORY-004 / AC-006: Record Type Specs Include Plugin Name
    """
    assert _catalog(registry) == [
        ("recipes", "note"),
        ("recipes", "dish"),
        ("travel", "trip"),
        ("journal", "note"),
        ("journal", "day"),
    ]


def test_record_types_are_found_by_their_plugin(registry: PluginRegistry) -> None:
    """STORY-004 / AC-003: Get Record Types for Plugin"""
    found = registry.get_record_types_for_plugin("recipes")
    assert [spec.name for spec in found] == ["note", "dish"]
    assert registry.get_record_types_for_plugin("unknown") == []


def test_plugins_are_found_by_their_record_type(registry: PluginRegistry) -> None:
    """STORY-004 / AC-004: Get Plugins for Record Type"""
    assert registry.get_plugins_for_record_type("note") == ["recipes", "journal"]
    assert registry.get_plugins_for_record_type("unknown") == []


def test_a_plugin_needs_no_record_types(registry: PluginRegistry) -> None:
    """
    STORY-001 / AC-003: Record Types Property Defaults Empty
    STORY-004 / AC-005: Plugin with No Record Types
    """
    # Given the catalog of the other plugins
    before = _catalog(registry)

    # When a plugin is registered that declares no record types
    registry.register(PlainToolProvider())

    # Then it is registered, and the catalog is the same
    assert registry.is_registered("plain")
    assert registry.get_record_types_for_plugin("plain") == []
    assert _catalog(registry) == before
