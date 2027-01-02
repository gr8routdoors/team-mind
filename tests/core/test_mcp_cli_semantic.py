"""
SPEC-008 / STORY-007: MCP Tool and CLI Semantic Type Parameter
"""

from pathlib import Path

import pytest
from command_line import run_command
from files import write_file
from stand_ins import StandInProcessor
from stored import read_records
from tool_calls import ask_for_text

from team_mind_mcp.cli import load_cli_config
from team_mind_mcp.ingestion_plugin import IngestionPlugin
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager

BOTH_TYPES = ["architecture_docs", "meeting_notes"]


@pytest.mark.parametrize(
    ("options", "received"),
    [
        pytest.param({"semantic_types": BOTH_TYPES}, BOTH_TYPES, id="AC-001 stated"),
        pytest.param({}, [], id="AC-003 not stated"),
    ],
)
async def test_the_tool_passes_on_the_semantic_types(
    registry: PluginRegistry,
    tenants: TenantStorageManager,
    page: Path,
    options: dict[str, list[str]],
    received: list[str],
) -> None:
    """
    AC-001: MCP Tool Accepts semantic_types Parameter
    AC-003: Parameter Propagates to Pipeline
    """
    # Given a plugin that takes everything, and one that takes architecture only
    everything, architecture = StandInProcessor("all"), StandInProcessor("some")
    registry.register(everything, semantic_types=["*"])
    registry.register(architecture, semantic_types=["architecture_docs"])

    # When a page is ingested with the tool
    tool = IngestionPlugin(registry, tenant_manager=tenants)
    answer = await ask_for_text(
        tool, "ingest_documents", uris=[page.as_uri()], **options
    )

    # Then the first plugin is told the types that were stated, which may be none
    assert "Stored 1 item." in answer
    assert [bundle.semantic_types for bundle in everything.received] == [received]

    # And the second receives the page only if its type was stated
    assert len(architecture.received) == (1 if received else 0)


def test_the_tool_offers_semantic_types_as_an_option(
    registry: PluginRegistry, tenants: TenantStorageManager
) -> None:
    """
    AC-001: MCP Tool Accepts semantic_types Parameter
    """
    # Given the tool that ingests documents
    plugin = IngestionPlugin(registry, tenants)
    tools = {tool.name: tool for tool in plugin.get_tools()}
    schema = tools["ingest_documents"].inputSchema

    # Then it takes a list of types, and can do without
    option = schema["properties"]["semantic_types"]
    assert (option["type"], option["items"]) == ("array", {"type": "string"})
    assert "semantic_types" not in schema.get("required", [])


@pytest.mark.parametrize(
    ("options", "stored"),
    [
        pytest.param(
            [
                "--semantic-type",
                "architecture_docs",
                "--semantic-type",
                "meeting_notes",
            ],
            "architecture_docs,meeting_notes",
            id="AC-002 stated",
        ),
        pytest.param([], "", id="AC-003 not stated"),
    ],
)
def test_the_command_passes_on_the_semantic_types(
    tenants: TenantStorageManager,
    storage: StorageAdapter,
    page: Path,
    options: list[str],
    stored: str,
) -> None:
    """
    AC-002: CLI Accepts Repeatable --semantic-type Flag
    AC-003: Parameter Propagates to Pipeline
    """
    # Given a page
    # When it is ingested with the command
    status = run_command("--db-path", tenants.base_path, "ingest", str(page), *options)

    # Then the page is stored with the types that were stated
    assert status == 0
    [document] = read_records(storage, "markdown_source")
    assert document.semantic_type == stored


@pytest.mark.parametrize(
    ("settings", "semantic_types"),
    [
        pytest.param(
            '[markdown_plugin]\nsemantic_types = ["*"]',
            {"markdown_plugin": ["*"]},
            id="a list",
        ),
        pytest.param(
            '[markdown_plugin]\nsemantic_types = "architecture_docs, meeting_notes"',
            {"markdown_plugin": BOTH_TYPES},
            id="a text",
        ),
        pytest.param(
            '[markdown_plugin]\nsemantic_types = ["*"]\n'
            '[code_plugin]\nsemantic_types = ["code_reviews"]',
            {"markdown_plugin": ["*"], "code_plugin": ["code_reviews"]},
            id="several plugins",
        ),
    ],
)
def test_the_settings_file_says_what_each_plugin_receives(
    isolated_home: Path, settings: str, semantic_types: dict[str, list[str]]
) -> None:
    """
    AC-004: CLI Config File Provides Default Semantic Types
    """
    # Given a settings file in the home folder
    write_file(isolated_home / ".team-mind.toml", settings)

    # When it is read, then it gives the semantic types of each plugin
    assert load_cli_config() == {
        plugin: {"semantic_types": types} for plugin, types in semantic_types.items()
    }


def test_a_setting_outside_a_plugin_is_pointed_out_and_ignored(
    isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Given a settings file with a setting above the first plugin's name
    settings = isolated_home / ".team-mind.toml"
    write_file(
        settings,
        'semantic_types = ["notes"]\n[markdown_plugin]\nsemantic_types = ["*"]',
    )

    # When it is read, then the plugin's own settings count
    assert load_cli_config() == {"markdown_plugin": {"semantic_types": ["*"]}}

    # And a message says what is ignored, and where it stands
    assert f"{settings}: semantic_types is ignored" in capsys.readouterr().err


def test_without_a_settings_file_markdown_receives_everything(
    isolated_home: Path,
) -> None:
    """
    AC-005: Missing Config File Uses Built-In Defaults
    """
    # Given a home folder without a settings file, and a path that leads to none
    missing = isolated_home / ".team-mind.toml"
    assert not missing.exists()

    # When the settings are read, then the built-in ones count
    builtin = {"markdown_plugin": {"semantic_types": ["*"]}}
    assert load_cli_config() == builtin
    assert load_cli_config(missing) == builtin
