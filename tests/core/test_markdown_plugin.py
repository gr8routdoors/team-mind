"""
What the Markdown plugin stores of a page, and what it reports.

SPEC-001 / STORY-004: Markdown Vector Plugin
SPEC-007 / STORY-002 and STORY-005: Default Reliability, Reliability Integration
SPEC-008 / STORY-008: Media Type and Semantic Type Awareness
SPEC-012 / STORY-005: MarkdownPlugin compliance
"""

import threading
from dataclasses import replace
from pathlib import Path

import pytest
from files import write_file
from ingesting import ingest
from stored import (
    NOTHING,
    WHOLE_RECORD,
    Parts,
    count_parts,
    read_records,
    read_vector,
    read_weight,
)

from team_mind_mcp import embedding
from team_mind_mcp.embedding import embed_text
from team_mind_mcp.ingestion import IngestionBundle, IngestionEvent, IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.server import PluginRegistry, RecordTypeSpec
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.toolkit import RecordValidationError, write_record

# --- Records ---


@pytest.mark.asyncio
@pytest.mark.usefixtures("markdown")
async def test_a_page_is_stored_with_a_segment_for_each_paragraph(
    storage: StorageAdapter, pipeline: IngestionPipeline, page: Path
) -> None:
    """
    SPEC-001 AC-001: Markdown Semantic Ingestion
    SPEC-012 AC-001: Markdown ingestion still yields parent + segments
    SPEC-012 AC-002: Chunk metadata is payload-only
    """
    # Given a page with two paragraphs
    uri = write_file(page, "Paragraph one.\n\nParagraph two.")

    # When it is ingested
    await ingest(pipeline, uri)

    # Then there is a record for the page, which only holds its segments
    source, *chunks = read_records(storage)
    assert (source.uri, source.record_type) == (uri, "markdown_source")
    assert source.parent_id is None
    assert source.metadata == {"source_uri": uri, "chunk_count": 2}
    assert count_parts(storage, source.id) == Parts(documents=1)

    # And a segment for each paragraph, with its text and nothing else
    assert [(chunk.uri, chunk.metadata) for chunk in chunks] == [
        (f"{uri}#chunk-0", {"chunk": "Paragraph one."}),
        (f"{uri}#chunk-1", {"chunk": "Paragraph two."}),
    ]

    # And each segment can be rated, and found by its text
    for chunk in chunks:
        assert (chunk.record_type, chunk.parent_id) == ("markdown_chunk", source.id)
        assert count_parts(storage, chunk.id) == WHOLE_RECORD
        expected = embed_text(chunk.metadata["chunk"])
        assert read_vector(storage, chunk.id) == pytest.approx(expected, abs=1e-5)


@pytest.mark.parametrize(
    "blank_line",
    ["\r\n\r\n", "\n  \n", "\n\t\n", "\n\n\n"],
    ids=["Windows", "with spaces", "with a tab", "two in a row"],
)
@pytest.mark.asyncio
@pytest.mark.usefixtures("markdown")
async def test_every_kind_of_blank_line_separates_paragraphs(
    storage: StorageAdapter, pipeline: IngestionPipeline, page: Path, blank_line: str
) -> None:
    # Given a page with such blank lines
    uri = write_file(page, f"One,\nstill one.{blank_line}Two.{blank_line}")

    # When it is ingested
    await ingest(pipeline, uri)

    # Then each paragraph is a chunk
    chunks = read_records(storage, "markdown_chunk")
    texts = [chunk.metadata["chunk"] for chunk in chunks]
    assert texts == ["One,\nstill one.", "Two."]


@pytest.mark.asyncio
@pytest.mark.usefixtures("markdown")
async def test_markdown_and_plain_text_are_stored_and_other_files_are_left_alone(
    storage: StorageAdapter, pipeline: IngestionPipeline, tmp_path: Path
) -> None:
    """
    SPEC-001 AC-003: Skips Non-Markdown Resources
    SPEC-008 AC-001: Declares Supported Media Types
    SPEC-008 AC-003: Stores media_type on Document
    SPEC-008 AC-004: Removes Hardcoded .md Extension Check
    """
    # Given a Markdown file, a plain text, and two files of other types
    page, text, table, image = [
        write_file(tmp_path / name, "Some text.")
        for name in ("page.md", "text.txt", "table.csv", "image.png")
    ]

    # When they are ingested together
    bundle = await ingest(pipeline, page, text, table, image)

    # Then the first two are stored with their media types
    records = read_records(storage)
    assert [(record.uri, record.media_type) for record in records] == [
        (page, "text/markdown"),
        (f"{page}#chunk-0", "text/markdown"),
        (text, "text/plain"),
        (f"{text}#chunk-0", "text/plain"),
    ]

    # And the caller can tell which files were not
    assert bundle.unaccepted == {table: "text/csv", image: "application/octet-stream"}


@pytest.mark.parametrize(
    ("semantic_types", "stored"),
    [
        ([], ""),
        (["architecture_docs"], "architecture_docs"),
        (["architecture_docs", "design"], "architecture_docs,design"),
    ],
    ids=["none", "one", "two"],
)
@pytest.mark.asyncio
async def test_records_and_events_have_the_semantic_types_of_the_page(
    storage: StorageAdapter,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    page: Path,
    semantic_types: list[str],
    stored: str,
) -> None:
    """
    SPEC-008 AC-002: Stores semantic_type on Document
    """
    # Given a page
    uri = page.as_uri()

    # When it is ingested with these semantic types
    bundle = await pipeline.ingest([uri], semantic_types=semantic_types)

    # Then both of its records have them
    source, chunk = read_records(storage)
    assert (source.semantic_type, chunk.semantic_type) == (stored, stored)

    # And so does the event for each of the two
    assert bundle is not None
    assert bundle.events == [
        IngestionEvent(
            plugin=markdown.name,
            record_type=record.record_type,
            uris=[uri],
            doc_ids=[record.id],
            semantic_types=semantic_types,
        )
        for record in (source, chunk)
    ]


# --- Validation ---


def test_a_chunk_has_to_be_a_text(
    storage: StorageAdapter, markdown: MarkdownPlugin
) -> None:
    """
    SPEC-012 AC-003: Markdown writes go through validation
    """
    # Given the record type of the chunks
    _, chunk = markdown.record_types

    # When one without a text is written, then it is refused
    with pytest.raises(RecordValidationError, match="chunk: 123 is not of type"):
        write_record(storage, chunk.name, {"chunk": 123}, "note://1", spec=chunk)
    assert count_parts(storage) == NOTHING


@pytest.mark.parametrize("record_type", ["markdown_source", "markdown_chunk"])
@pytest.mark.asyncio
async def test_the_plugin_stores_nothing_that_its_schemas_refuse(
    storage: StorageAdapter,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    page: Path,
    monkeypatch: pytest.MonkeyPatch,
    record_type: str,
) -> None:
    """
    SPEC-012 AC-003: No unvalidated write path exists for the plugin
    """
    # Given a schema that asks for a field that the plugin never writes
    specs = markdown.record_types
    [strict] = [spec for spec in specs if spec.name == record_type]
    strict.schema["required"] = ["missing"]
    monkeypatch.setattr(MarkdownPlugin, "record_types", specs)

    # When a page is ingested
    bundle = await ingest(pipeline, page.as_uri())

    # Then it is refused, and nothing of it is stored
    reason = bundle.failures[page.as_uri()]
    assert f"'{record_type}' failed validation: 'missing' is a required" in reason
    assert count_parts(storage) == NOTHING


# --- Reliability ---


class ReliableMarkdown(MarkdownPlugin):
    """Declares a default reliability for its chunks."""

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        source, chunk = super().record_types
        return [source, replace(chunk, default_reliability=0.5)]


class CertainMarkdown(MarkdownPlugin):
    """Is always as certain, whatever the caller says."""

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        return await super().process_bundle(replace(bundle, reliability_hint=0.95))


@pytest.mark.parametrize(
    ("plugin_type", "hint", "score"),
    [
        pytest.param(MarkdownPlugin, 0.8, 0.8, id="AC-001 hint"),
        pytest.param(ReliableMarkdown, None, 0.5, id="AC-002 default"),
        pytest.param(ReliableMarkdown, 0.8, 0.8, id="AC-001 hint before default"),
        pytest.param(MarkdownPlugin, None, 0.0, id="AC-003 neither"),
        pytest.param(CertainMarkdown, 0.3, 0.95, id="AC-004 plugin before hint"),
    ],
)
@pytest.mark.asyncio
async def test_a_chunk_starts_with_the_reliability_of_its_page(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    tenants: TenantStorageManager,
    page: Path,
    plugin_type: type[MarkdownPlugin],
    hint: float | None,
    score: float,
) -> None:
    """
    SPEC-007 / STORY-005
    AC-001: Uses Hint When Provided
    AC-002: Falls Back to Default
    AC-003: No Hint No Default Uses Zero
    AC-004: Plugin Can Override Hint

    SPEC-007 / STORY-002
    AC-001 and AC-003: A record type needs no default reliability
    AC-002: Plugin Declares Default
    """
    # Given a plugin, and a page with two paragraphs
    registry.register(plugin_type(tenants), semantic_types=["*"])
    uri = write_file(page, "One.\n\nTwo.")

    # When the page is ingested with or without a reliability
    await pipeline.ingest([uri], reliability_hint=hint)

    # Then both chunks have the score
    chunks = read_records(storage, "markdown_chunk")
    scores = [read_weight(storage, chunk.id).usage_score for chunk in chunks]
    assert scores == [score, score]


# --- The search tool, and the model behind it ---


@pytest.mark.usefixtures("markdown")
def test_the_plugin_offers_semantic_search(registry: PluginRegistry) -> None:
    """
    SPEC-001 AC-002: Tool Registration
    """
    assert [tool.name for tool in registry.get_all_tools()] == ["semantic_search"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("markdown")
async def test_many_files_try_a_missing_model_once(
    pipeline: IngestionPipeline, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given several pages, and a computer that can't download the search model
    downloads: list[str] = []

    def fail(_repository: str, file: str, **_options: object) -> str:
        downloads.append(file)
        raise ConnectionError("no network")

    monkeypatch.setattr(embedding, "hf_hub_download", fail)
    monkeypatch.setattr(embedding, "model_loader", embedding.ModelLoader())
    monkeypatch.delenv(embedding.MODEL_FOLDER_VARIABLE)
    pages = [write_file(tmp_path / f"{number}.md", "Hi.") for number in range(5)]

    # When they are ingested together
    bundle = await ingest(pipeline, *pages)

    # Then each one is reported with the reason, after a single try
    assert list(bundle.failures) == pages
    assert all("no network" in reason for reason in bundle.failures.values())
    assert len(downloads) == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("markdown")
async def test_a_long_document_is_embedded_in_the_background(
    pipeline: IngestionPipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a document with many paragraphs
    text = "\n\n".join(f"Paragraph {number}." for number in range(200))
    embed_texts = embedding.embed_texts
    threads: list[threading.Thread] = []
    sizes: list[int] = []

    def embed(texts: list[str]) -> list[list[float]]:
        threads.append(threading.current_thread())
        sizes.append(len(texts))
        return embed_texts(texts)

    monkeypatch.setattr(embedding, "embed_texts", embed)

    # When it is ingested
    await ingest(pipeline, sent={"note://long": text})

    # Then other work can go on meanwhile, and stop it before the end
    assert threading.current_thread() not in threads
    assert sum(sizes) == 200
    assert max(sizes) < 200
