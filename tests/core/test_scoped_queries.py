"""
SPEC-002 / STORY-003: Scoped Storage Queries
"""

import pytest
from stored import find_uris, save_record, vector

from team_mind_mcp.storage import RecordStore
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore


@pytest.fixture
async def scattered(records: SqliteRecordStore) -> SqliteRecordStore:
    """Six records of three plugins, each further from ``vector(0.0)``."""
    for distance, (uri, plugin, record_type) in enumerate(
        [
            ("xa1", "plugin_x", "type_a"),
            ("xb1", "plugin_x", "type_b"),
            ("ya1", "plugin_y", "type_a"),
            ("yc1", "plugin_y", "type_c"),
            ("xa2", "plugin_x", "type_a"),
            ("zb1", "plugin_z", "type_b"),
        ]
    ):
        await save_record(
            records,
            uri,
            near=vector(float(distance)),
            plugin=plugin,
            record_type=record_type,
        )
    return records


@pytest.mark.parametrize(
    ("plugins", "record_types", "found"),
    [
        pytest.param(
            None,
            None,
            ["xa1", "xb1", "ya1", "yc1", "xa2", "zb1"],
            id="AC-001 unfiltered",
        ),
        pytest.param(None, ["type_a"], ["xa1", "ya1", "xa2"], id="AC-002 one type"),
        pytest.param(
            None,
            ["type_a", "type_b"],
            ["xa1", "xb1", "ya1", "xa2", "zb1"],
            id="AC-003 several types",
        ),
        pytest.param(["plugin_x"], None, ["xa1", "xb1", "xa2"], id="AC-004 one plugin"),
        pytest.param(
            ["plugin_x", "plugin_y"],
            None,
            ["xa1", "xb1", "ya1", "yc1", "xa2"],
            id="AC-005 several plugins",
        ),
        pytest.param(["plugin_x"], ["type_a"], ["xa1", "xa2"], id="AC-006 both"),
        pytest.param(None, [], [], id="AC-007 no type"),
        pytest.param([], None, [], id="AC-007 no plugin"),
    ],
)
async def test_a_search_keeps_to_the_plugins_and_types_it_names(
    scattered: RecordStore,
    plugins: list[str] | None,
    record_types: list[str] | None,
    found: list[str],
) -> None:
    """
    AC-001: Unfiltered Search Returns All
    AC-002: Filter by Single Record Type
    AC-003: Filter by Multiple Record Types
    AC-004: Filter by Single Plugin
    AC-005: Filter by Multiple Plugins
    AC-006: Combined Plugin and Record Type Filter
    AC-007: Empty Filter List Returns Nothing
    """
    # Given records of several plugins and types
    # When some of them are asked for, then exactly those are found, nearest first
    nearest = vector(0.0)
    assert (
        await find_uris(scattered, nearest, plugins=plugins, record_types=record_types)
        == found
    )


async def test_the_limit_counts_only_what_the_filter_lets_through(
    scattered: RecordStore,
) -> None:
    """
    AC-008: Filters with a KNN Limit
    """
    # Given two records of a type, behind and between nearer ones of other types
    # When two of that type are asked for, then both are found
    found = await find_uris(scattered, vector(0.0), limit=2, record_types=["type_b"])
    assert found == ["xb1", "zb1"]
