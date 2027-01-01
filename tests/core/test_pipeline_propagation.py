"""
SPEC-007 / STORY-001: Reliability Hint on IngestionBundle
SPEC-007 / STORY-004: Pipeline and MCP Tool Propagation

A reliability can be stated in the code, in a tool call and on the command line.
"""

from pathlib import Path
from typing import Any

import pytest
from stand_ins import StandInProcessor
from stored import read_records, read_weight
from tool_calls import ask_for_text

from team_mind_mcp import cli
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.ingestion_plugin import IngestionPlugin
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager

stated_or_not = pytest.mark.parametrize(
    ("options", "hint"),
    [
        pytest.param({"reliability_hint": 0.8}, 0.8, id="stated"),
        pytest.param({}, None, id="AC-004 not stated"),
    ],
)


@pytest.fixture
def processor(registry: PluginRegistry) -> StandInProcessor:
    """A processor that receives everything."""
    plugin = StandInProcessor()
    registry.register(plugin, semantic_types=["*"])
    return plugin


@pytest.mark.asyncio
@stated_or_not
async def test_the_pipeline_hands_on_the_reliability(
    pipeline: IngestionPipeline,
    processor: StandInProcessor,
    page: Path,
    options: dict[str, Any],
    hint: float | None,
) -> None:
    """
    AC-001: Pipeline Accepts Hint
    AC-004: No Hint Means None
    """
    # When a page is ingested
    bundle = await pipeline.ingest([page.as_uri()], **options)

    # Then the processor's bundle has the hint, and so has the returned one
    assert [received.reliability_hint for received in processor.received] == [hint]
    assert bundle is not None
    assert bundle.reliability_hint == hint


@pytest.mark.asyncio
@stated_or_not
async def test_the_tool_hands_on_the_reliability(
    registry: PluginRegistry,
    tenants: TenantStorageManager,
    processor: StandInProcessor,
    page: Path,
    options: dict[str, Any],
    hint: float | None,
) -> None:
    """
    AC-002: MCP Tool Accepts Hint
    AC-004: No Hint Means None
    """
    # Given the ingestion tool, which offers the option
    plugin = IngestionPlugin(registry, tenant_manager=tenants)
    [schema] = [
        tool.inputSchema
        for tool in plugin.get_tools()
        if tool.name == "ingest_documents"
    ]
    assert schema["properties"]["reliability_hint"]["type"] == "number"

    # When it is called, then the processor's bundle has the hint
    await ask_for_text(plugin, "ingest_documents", uris=[page.as_uri()], **options)
    assert [received.reliability_hint for received in processor.received] == [hint]


@pytest.mark.parametrize(
    ("options", "score"),
    [
        pytest.param(["--reliability", "0.8"], 0.8, id="stated"),
        pytest.param([], 0.0, id="not stated"),
    ],
)
def test_the_command_line_hands_on_the_reliability(
    monkeypatch: pytest.MonkeyPatch,
    tenants: TenantStorageManager,
    storage: StorageAdapter,
    page: Path,
    options: list[str],
    score: float,
) -> None:
    """AC-003: CLI Accepts Flag"""
    # Given a command to ingest a page
    command = ["team-mind-mcp", "--db-path", tenants.base_path, "ingest", str(page)]
    monkeypatch.setattr("sys.argv", [*command, *options])

    # When it is run
    assert cli.main() == 0

    # Then the reliability is the score that the page's text starts with
    [chunk] = read_records(storage, "markdown_chunk")
    assert read_weight(storage, chunk.id).usage_score == score
