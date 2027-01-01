"""
SPEC-001 / STORY-003: URI-based Bundle Ingestion Loop
SPEC-001 / STORY-008: Live MCP Ingestion Tool
"""

from pathlib import Path

import pytest
from files import write_file
from stand_ins import StandInProcessor
from tool_calls import ask_for_text

from team_mind_mcp.ingestion import (
    IngestionBundle,
    IngestionEvent,
    IngestionPipeline,
    ResourceResolver,
)
from team_mind_mcp.ingestion_plugin import IngestionPlugin
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.tenant_manager import TenantStorageManager


class CarelessProcessor(StandInProcessor):
    """Empties the list of files that it is given."""

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        bundle.uris.clear()
        return await super().process_bundle(bundle)


@pytest.fixture
def processor(registry: PluginRegistry) -> StandInProcessor:
    """A processor that receives everything."""
    plugin = StandInProcessor()
    registry.register(plugin, semantic_types=["*"])
    return plugin


@pytest.fixture
def tool(registry: PluginRegistry, tenants: TenantStorageManager) -> IngestionPlugin:
    """The plugin with the ingestion tool."""
    return IngestionPlugin(registry, tenant_manager=tenants)


# --- STORY-003: URI-based Bundle Ingestion Loop ---


@pytest.mark.asyncio
async def test_each_processor_gets_a_bundle_of_its_own(
    registry: PluginRegistry, pipeline: IngestionPipeline, tmp_path: Path
) -> None:
    """AC-001: Successful Broadcast"""
    # Given two processors, of which the first changes its bundle
    careless, other = CarelessProcessor("careless"), StandInProcessor("other")
    registry.register(careless, semantic_types=["*"])
    registry.register(other, semantic_types=["*"])

    # When two files are ingested
    files = [write_file(tmp_path / name, "Text.") for name in ("a.md", "b.md")]
    bundle = await pipeline.ingest(files)

    # Then each is called once, and only the first one's own bundle is changed
    assert [received.uris for received in careless.received] == [[]]
    assert [received.uris for received in other.received] == [files]
    assert bundle is not None
    assert bundle.uris == files


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("uri", "reason"),
    [
        ("unknown://xyz", "Unsupported URI schema: unknown"),
        ("http://[bad", "Invalid IPv6 URL"),
    ],
)
async def test_an_address_that_cannot_be_used_costs_only_itself(
    pipeline: IngestionPipeline,
    processor: StandInProcessor,
    page: Path,
    uri: str,
    reason: str,
) -> None:
    """AC-002: Unsupported URIs"""
    # Given an address that the resolver refuses
    with pytest.raises(ValueError, match=reason):
        ResourceResolver.resolve([uri])

    # When it is ingested together with a file
    bundle = await pipeline.ingest([uri, page.as_uri()])

    # Then it is listed with the reason, and the file is ingested
    assert bundle is not None
    assert list(bundle.failures) == [uri]
    assert reason in bundle.failures[uri]
    assert [received.uris for received in processor.received] == [[page.as_uri()]]


@pytest.mark.asyncio
async def test_an_empty_folder_is_nothing_to_ingest(
    pipeline: IngestionPipeline, processor: StandInProcessor, tmp_path: Path
) -> None:
    """AC-003: Empty Bundle Prevention"""
    # Given a folder
    folder = tmp_path / "folder"
    folder.mkdir()

    # When it is ingested while it is empty, then no processor is called
    assert await pipeline.ingest([folder.as_uri()]) is None
    assert processor.received == []

    # When it holds a file, then that is ingested
    note = write_file(folder / "note.md", "Text.")
    await pipeline.ingest([folder.as_uri()])
    assert [received.uris for received in processor.received] == [[note]]


# --- STORY-008: Live MCP Ingestion Tool ---


def test_the_ingestion_tool_is_offered(
    registry: PluginRegistry, tool: IngestionPlugin
) -> None:
    """AC-001: Plugin Instantiation"""
    registry.register(tool)
    offered = {each.name: each.inputSchema for each in registry.get_all_tools()}
    assert offered["ingest_documents"]["properties"]["uris"]["type"] == "array"


@pytest.mark.asyncio
async def test_the_tool_ingests_and_names_what_it_could_not(
    tool: IngestionPlugin, processor: StandInProcessor, page: Path
) -> None:
    """
    AC-002: Successful Execution Broadcast
    AC-003: Graceful Error Handling
    """
    # Given a file, and another one that doesn't exist
    missing = page.with_name("missing.md").as_uri()
    reason = f"Not stored: {missing} (URI path does not exist: {missing})."

    # When the tool is asked for both, then the first is stored, and the other is named
    answer = await ask_for_text(tool, "ingest_documents", uris=[page.as_uri(), missing])
    assert answer == f"Stored 1 item. {reason}"
    assert [received.uris for received in processor.received] == [[page.as_uri()]]

    # When it is asked for the missing one alone, then it says that nothing is stored
    answer = await ask_for_text(tool, "ingest_documents", uris=[missing])
    assert answer == f"Nothing was stored. {reason}"
