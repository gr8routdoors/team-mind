"""
SPEC-002 / STORY-006: Migrate Existing Plugins to Record Types
SPEC-009 / STORY-004: MarkdownPlugin
"""

from pathlib import Path

import pytest
from looking_inside import read_records
from stored import save_record
from tool_calls import ask

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.storage import RecordStore
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore


def test_markdown_declares_a_source_and_its_chunks(markdown: MarkdownPlugin) -> None:
    """AC-001: MarkdownPlugin Declares Record Type"""
    # Given the Markdown plugin
    # When its record types are read
    source, chunk = markdown.record_types

    # Then there is one for a whole file, and one for each part of it
    assert (source.name, chunk.name) == ("markdown_source", "markdown_chunk")

    # And the second says what it is, and what its metadata holds
    assert chunk.description
    assert list(chunk.schema["properties"]) == ["chunk"]


async def test_records_say_which_plugin_and_type_they_are_of(
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    records: SqliteRecordStore,
    page: Path,
) -> None:
    """
    AC-002: MarkdownPlugin Passes Plugin and Record Type on Save
    AC-005: Results Include Plugin and Record Type
    """
    # Given a Markdown file
    # When it is ingested
    await pipeline.ingest([page.as_uri()])

    # Then the file and its one chunk are stored as records of the plugin
    stored = [(record.plugin, record.record_type) for record in read_records(records)]
    assert stored == [
        ("markdown_plugin", "markdown_source"),
        ("markdown_plugin", "markdown_chunk"),
    ]

    # And a search result says so too, next to its metadata
    [found] = await ask(markdown, "semantic_search", query="text")
    assert (found["plugin"], found["record_type"]) == stored[1]
    assert found["metadata"] == {"chunk": "Some text."}


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        pytest.param(
            {},
            {"note of a", "task of a", "note of b", "note of c"},
            id="AC-003 no filter",
        ),
        pytest.param(
            {"plugins": ["a"]}, {"note of a", "task of a"}, id="AC-003 a plugin"
        ),
        pytest.param(
            {"record_types": ["task"]}, {"task of a"}, id="AC-003 a record type"
        ),
        pytest.param(
            {"plugins": ["a", "b"]},
            {"note of a", "task of a", "note of b"},
            id="AC-004 two plugins",
        ),
        pytest.param(
            {"plugins": ["a", "b"], "record_types": ["note"]},
            {"note of a", "note of b"},
            id="AC-004 two plugins and a record type",
        ),
    ],
)
async def test_a_search_can_be_limited_to_plugins_and_record_types(
    markdown: MarkdownPlugin,
    records: RecordStore,
    filters: dict[str, list[str]],
    expected: set[str],
) -> None:
    """
    AC-003: Semantic Search Accepts Plugin and Record Type Filters
    AC-004: Semantic Search Multi-Value Filters
    """
    # Given records of three plugins and two types
    saved = [("a", "note"), ("a", "task"), ("b", "note"), ("c", "note")]
    for plugin, record_type in saved:
        uri = f"{record_type} of {plugin}"
        await save_record(records, uri, plugin=plugin, record_type=record_type)

    # When they are searched with filters, then only those that fit are found
    found = await ask(markdown, "semantic_search", query="travel", **filters)
    assert {record["uri"] for record in found} == expected
