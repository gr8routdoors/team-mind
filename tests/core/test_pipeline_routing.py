"""
SPEC-008 / STORY-003: Semantic Types on Plugin Registration
SPEC-008 / STORY-004: Semantic Types on IngestionBundle and IngestionEvent
SPEC-008 / STORY-005: Pipeline Semantic Type Routing
"""

from pathlib import Path

import pytest
from files import write_file
from loadable_plugins import PROCESSOR
from stand_ins import StandInProcessor
from tool_calls import ask

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.lifecycle import LifecyclePlugin, load_persisted_plugins
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.tenant_manager import TenantStorageManager

# --- STORY-005: Pipeline Semantic Type Routing ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("semantic_types", "receivers"),
    [
        pytest.param(
            ["designs"],
            ["designs", "designs_too", "everything"],
            id="AC-001 AC-004 AC-006 one type",
        ),
        pytest.param(
            ["designs", "meetings"],
            ["designs", "designs_too", "meetings", "everything"],
            id="any of several types",
        ),
        pytest.param([], ["everything"], id="AC-003 no types"),
        pytest.param(None, ["everything"], id="AC-003 types left out"),
        pytest.param(["recipes"], ["everything"], id="a type that nobody names"),
    ],
)
async def test_a_bundle_goes_to_the_processors_for_its_semantic_types(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    page: Path,
    semantic_types: list[str] | None,
    receivers: list[str],
) -> None:
    """
    AC-001: Routes to Processors Registered for Semantic Type
    AC-003: Empty semantic_types Routes to Wildcard Processors Only
    AC-004: Multiple Processors for Same Semantic Type
    AC-006: Wildcard Processor Receives All Bundles
    STORY-004 / AC-001: IngestionBundle Has semantic_types Field
    STORY-004 / AC-004: Default semantic_types Is Empty List
    """
    # Given processors for various semantic types, and one that isn't enabled for any
    registered_for = {
        "designs": ["designs", "drafts"],
        "designs_too": ["designs"],
        "meetings": ["meetings"],
        "everything": ["*"],
        "not_enabled": None,
    }
    processors = {name: StandInProcessor(name) for name in registered_for}
    for name, types in registered_for.items():
        registry.register(processors[name], semantic_types=types)

    # When a page is ingested
    bundle = await pipeline.ingest([page.as_uri()], semantic_types=semantic_types)

    # Then only the processors for its types receive it, each of them once
    received = {
        name: [(sent.uris, sent.semantic_types) for sent in processor.received]
        for name, processor in processors.items()
    }
    page_with_types = ([page.as_uri()], semantic_types or [])
    assert received == {
        name: [page_with_types] if name in receivers else [] for name in processors
    }

    # And the returned bundle has the same types
    assert bundle is not None
    assert bundle.semantic_types == (semantic_types or [])


@pytest.mark.asyncio
async def test_a_bundle_that_no_processor_is_for_gives_no_events(
    registry: PluginRegistry, pipeline: IngestionPipeline, page: Path
) -> None:
    """AC-005: No Matching Processors Returns Empty Results"""
    # Given a processor for another semantic type
    registry.register(StandInProcessor(), semantic_types=["designs"])

    # When a page is ingested
    bundle = await pipeline.ingest([page.as_uri()], semantic_types=["unknown_type"])

    # Then there are no events, and the page is listed as accepted by nobody
    assert bundle is not None
    assert bundle.events == []
    assert bundle.unaccepted == {page.as_uri(): "text/markdown"}


@pytest.mark.asyncio
async def test_a_processor_gets_only_the_media_types_it_supports(
    registry: PluginRegistry, pipeline: IngestionPipeline, tmp_path: Path
) -> None:
    """
    AC-002: Filters URIs by Processor Media Types
    STORY-002 / AC-002: Processor Declares Media Types
    """
    # Given a processor for Markdown, and one for JSON
    for_markdown = StandInProcessor("markdown", media_types=["text/markdown"])
    for_json = StandInProcessor("json", media_types=["application/json"])
    registry.register(for_markdown, semantic_types=["*"])
    registry.register(for_json, semantic_types=["*"])

    # When files of several types are ingested, and none of them is JSON
    page, *_ = files = [
        write_file(tmp_path / name, "Text.")
        for name in ("page.md", "notes.txt", "script.py")
    ]
    await pipeline.ingest(files)

    # Then the first gets only the page, and the second isn't called
    assert [received.uris for received in for_markdown.received] == [[page]]
    assert for_json.received == []


# --- STORY-003: Semantic Types on Plugin Registration ---


@pytest.mark.asyncio
async def test_a_processor_is_registered_for_the_same_types_after_a_restart(
    registry: PluginRegistry, tenants: TenantStorageManager
) -> None:
    """
    AC-001: Store Semantic Types on Registration
    AC-002: Store Supported Media Types on Registration
    AC-003: Retrieve Registered Semantic Types
    """
    # Given a processor that was added with semantic types and media types
    answer = await ask(
        LifecyclePlugin(registry, tenants),
        "register_plugin",
        module_path=PROCESSOR,
        semantic_types=["designs", "meetings"],
        supported_media_types=["text/markdown", "text/plain"],
    )
    assert answer["semantic_types"] == ["designs", "meetings"]
    [before] = registry.get_ingest_processors()
    assert registry.get_semantic_types(before) == ["designs", "meetings"]

    # When Team Mind starts again
    tenants.close()
    tenants.initialize()
    registry = PluginRegistry()
    load_persisted_plugins(tenants, registry)

    # Then it receives the same types as before
    [after] = registry.get_ingest_processors()
    assert registry.get_semantic_types(after) == ["designs", "meetings"]
    assert registry.get_media_types(after) == ["text/markdown", "text/plain"]


def test_a_processor_that_was_removed_receives_nothing(
    registry: PluginRegistry,
) -> None:
    # Given a processor for a semantic type
    processor = StandInProcessor("processor")
    registry.register(processor, semantic_types=["designs"])
    assert registry.get_processors_for_semantic_types(["designs"]) == [processor]

    # When it is removed
    registry.unregister("processor")

    # Then nothing is sent to it, and its types are forgotten
    assert registry.get_processors_for_semantic_types(["designs"]) == []
    assert registry.get_semantic_types(processor) == []
