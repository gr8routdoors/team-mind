"""
SPEC-003 / STORY-001: IngestionEvent Data Model
SPEC-003 / STORY-002: Rename IngestListener to IngestProcessor
SPEC-003 / STORY-003: IngestObserver Interface
SPEC-008 / STORY-002: Supported Media Types on IngestProcessor

What a plugin has to do itself, and what it gets by default.
"""

import json
from dataclasses import asdict
from pathlib import Path

import pytest
from files import write_file
from stand_ins import StandInObserver
from stored import read_records

from team_mind_mcp import server
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.server import IngestObserver, IngestProcessor, PluginRegistry
from team_mind_mcp.storage import StorageAdapter


class PlainProcessor(IngestProcessor):
    """Declares nothing but its name."""

    @property
    def name(self) -> str:
        return "plain_processor"


class PlainObserver(IngestObserver):
    """Declares nothing but its name."""

    @property
    def name(self) -> str:
        return "plain_observer"


@pytest.mark.parametrize("interface", [IngestProcessor, IngestObserver])
def test_a_plugin_needs_a_name(
    interface: type[IngestProcessor] | type[IngestObserver],
) -> None:
    """
    SPEC-003 / STORY-002 / AC-001: IngestProcessor ABC Exists
    SPEC-003 / STORY-003 / AC-001: IngestObserver ABC Exists
    """
    with pytest.raises(TypeError, match=r"abstract method '?name"):
        interface()


def test_the_listener_interface_is_gone() -> None:
    """SPEC-003 / STORY-002 / AC-002: IngestListener No Longer Importable"""
    assert not hasattr(server, "IngestListener")


@pytest.mark.asyncio
async def test_a_processor_with_only_a_name_takes_any_file_and_stores_nothing(
    registry: PluginRegistry, pipeline: IngestionPipeline, tmp_path: Path
) -> None:
    """
    SPEC-003 / STORY-002 / AC-005: Registry Tracks Processors
    SPEC-008 / STORY-002 / AC-001: Default supported_media_types Is None
    SPEC-008 / STORY-002 / AC-003: Existing Processors Unaffected
    """
    # Given a processor that declares nothing but its name
    processor = PlainProcessor()
    registry.register(processor, semantic_types=["*"])
    assert registry.get_ingest_processors() == [processor]
    assert processor.supported_media_types is None

    # When files of a known and an unknown type are ingested
    files = [write_file(tmp_path / name, "Text.") for name in ("a.md", "b.unknown")]
    bundle = await pipeline.ingest(files)

    # Then it accepted both, and had nothing to store for them
    assert bundle is not None
    assert bundle.unchanged_uris == files
    assert bundle.events == []


@pytest.mark.asyncio
async def test_an_observer_with_only_a_name_lets_everything_pass(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    page: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    SPEC-003 / STORY-003 / AC-003: Observer Registered in Registry
    SPEC-003 / STORY-003 / AC-004: Observer Default No-Op
    """
    # Given an observer that declares nothing but its name, next to another one
    plain, attentive = PlainObserver(), StandInObserver()
    registry.register(plain)
    registry.register(attentive)
    assert registry.get_ingest_observers() == [plain, attentive]

    # When something is ingested, then both are told, and nothing goes wrong
    await pipeline.ingest([page.as_uri()])
    assert attentive.calls == [[]]
    assert caplog.messages == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("markdown")
async def test_the_markdown_plugin_reports_what_it_stored(
    pipeline: IngestionPipeline, storage: StorageAdapter, tmp_path: Path
) -> None:
    """
    SPEC-003 / STORY-001 / AC-001: Event Fields
    SPEC-003 / STORY-001 / AC-002: Event Serializable
    SPEC-003 / STORY-002 / AC-003: process_bundle Returns Events
    SPEC-003 / STORY-002 / AC-004: MarkdownPlugin Returns Events
    SPEC-011 / STORY-008: An event for the documents, and one for their segments
    """
    # Given a file with two paragraphs, and one with a single one
    files = [
        write_file(tmp_path / "a.md", "First.\n\nSecond."),
        write_file(tmp_path / "b.md", "Third."),
    ]

    # When they are ingested
    bundle = await pipeline.ingest(files, semantic_types=["recipes"])

    # Then there is an event for each record type, with the ids of all its records
    assert bundle is not None
    reported = json.loads(json.dumps([asdict(event) for event in bundle.events]))
    sources, chunks = (
        [record.id for record in read_records(storage, record_type)]
        for record_type in ("markdown_source", "markdown_chunk")
    )
    assert (len(sources), len(chunks)) == (2, 3)
    assert reported == [
        {
            "plugin": "markdown_plugin",
            "record_type": record_type,
            "uris": files,
            "doc_ids": doc_ids,
            "semantic_types": ["recipes"],
            "tenant_id": "default",
        }
        for record_type, doc_ids in (
            ("markdown_source", sources),
            ("markdown_chunk", chunks),
        )
    ]
