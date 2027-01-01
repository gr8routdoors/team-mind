"""
STORY-004: Markdown Vector Plugin
"""

import threading

import pytest

from team_mind_mcp import embedding
from team_mind_mcp.ingestion import IngestionBundle, IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.server import MCPGateway, PluginRegistry
from team_mind_mcp.storage import StorageAdapter


@pytest.mark.asyncio
async def test_markdown_semantic_ingestion(tmp_path, tenants):
    """
    AC-001: Markdown Semantic Ingestion
    """
    db_path = tmp_path / "test.db"
    storage = StorageAdapter(str(db_path))
    storage.initialize()

    # Given the MarkdownPlugin is active
    plugin = MarkdownPlugin(tenants)

    # Create a dummy markdown file
    md_file = tmp_path / "test.md"
    md_file.write_text("Paragraph one.\n\nParagraph two.")

    # When it receives a .process_bundle() event containing a .md resource
    bundle = IngestionBundle(uris=[md_file.as_uri()], storage=storage)
    await plugin.process_bundle(bundle)

    # Then it chunks the text and requests embeddings for each chunk
    # And it stores the embeddings along with the Source Pointer (URI) in the StorageAdapter
    # Verify in DB
    with storage._conn:
        cursor = storage._conn.execute("SELECT uri, metadata FROM documents")
        rows = cursor.fetchall()

    # Now includes: 1 parent (markdown_source) + 2 chunks (markdown_chunk)
    assert len(rows) == 3
    # Parent row uses the base URI
    assert rows[0][0] == md_file.as_uri()
    # Chunk rows use the segment URI convention
    assert rows[1][0] == f"{md_file.as_uri()}#chunk-0"
    assert "Paragraph one" in rows[1][1]
    assert rows[2][0] == f"{md_file.as_uri()}#chunk-1"
    assert "Paragraph two" in rows[2][1]

    storage.close()


@pytest.mark.parametrize(
    "blank_line",
    ["\r\n\r\n", "\n  \n", "\n\t\n", "\n\n\n"],
    ids=["Windows", "with spaces", "with a tab", "two in a row"],
)
@pytest.mark.asyncio
async def test_every_kind_of_blank_line_separates_paragraphs(
    tmp_path, tenants, blank_line
):
    # Given a file with such blank lines
    file = tmp_path / "test.md"
    file.write_bytes(f"One,\nstill one.{blank_line}Two.{blank_line}".encode())
    storage = tenants.get_adapter("default")

    # When it is ingested
    bundle = IngestionBundle(uris=[file.as_uri()], storage=storage)
    await MarkdownPlugin(tenants).process_bundle(bundle)

    # Then each paragraph is a chunk
    found = storage.get_document_with_segments(1)["segments"]
    chunks = [segment["metadata"]["chunk"] for segment in found]
    assert chunks == ["One,\nstill one.", "Two."]


@pytest.mark.asyncio
async def test_markdown_tool_registration(tmp_path, tenants):
    """
    AC-002: Tool Registration
    """
    db_path = tmp_path / "test.db"
    storage = StorageAdapter(str(db_path))
    storage.initialize()

    # Given the MCPGateway and PluginRegistry are online
    gateway = MCPGateway()

    # When the MarkdownPlugin initializes
    plugin = MarkdownPlugin(tenants)
    gateway.registry.register(plugin, semantic_types=["*"])

    # Then it successfully registers the semantic_search tool
    # And it is visible to MCP clients
    tools = gateway.registry.get_all_tools()
    assert any(tool.name == "semantic_search" for tool in tools)

    storage.close()


@pytest.mark.asyncio
async def test_markdown_processes_only_passed_uris(tmp_path, tenants):
    """
    AC-003 (updated): Media type filtering is done by the pipeline before the plugin.
    The plugin processes all URIs it receives. This test verifies the pipeline-level
    filtering works: only supported media type files reach the plugin.
    """
    db_path = tmp_path / "test.db"
    storage = StorageAdapter(str(db_path))
    storage.initialize()
    plugin = MarkdownPlugin(tenants)

    # Given a bundle containing only notes.md (pipeline already filtered out image.png)
    notes_file = tmp_path / "notes.md"
    notes_file.write_text("Hello markdown")

    # When the MarkdownPlugin processes the bundle (pipeline pre-filtered URIs)
    bundle = IngestionBundle(uris=[notes_file.as_uri()], storage=storage)
    await plugin.process_bundle(bundle)

    # Then it successfully parses notes.md
    with storage._conn:
        cursor = storage._conn.execute("SELECT uri FROM documents")
        rows = cursor.fetchall()

    # Now includes: 1 parent (markdown_source) + 1 chunk (markdown_chunk)
    assert len(rows) == 2
    assert rows[0][0] == notes_file.as_uri()
    assert rows[1][0] == f"{notes_file.as_uri()}#chunk-0"

    storage.close()


@pytest.mark.asyncio
async def test_an_image_next_to_a_note_is_left_alone(tmp_path, tenants):
    """
    AC-003: a note and a file of another type, ingested together
    """
    # Given a folder with a note and an image
    (tmp_path / "notes").mkdir()
    note = tmp_path / "notes" / "notes.md"
    note.write_text("Hello markdown")
    image = tmp_path / "notes" / "image.png"
    image.write_bytes(b"\x89PNG")
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])

    # When both are ingested
    pipeline = IngestionPipeline(registry, tenant_manager=tenants)
    bundle = await pipeline.ingest([note.as_uri(), image.as_uri()])

    # Then only the note is stored, and the caller can tell which file was not
    storage = tenants.get_adapter("default")
    uris = {row[0] for row in storage._conn.execute("SELECT uri FROM documents")}
    assert uris == {note.as_uri(), f"{note.as_uri()}#chunk-0"}
    assert image.as_uri() in bundle.unaccepted


@pytest.mark.asyncio
async def test_many_files_try_a_missing_model_once(tmp_path, tenants, monkeypatch):
    # Given several notes, and a computer that can't download the search model
    downloads = []

    def fail(repository, file, **options):
        downloads.append(file)
        raise ConnectionError("no network")

    monkeypatch.setattr(embedding, "hf_hub_download", fail)
    monkeypatch.setattr(embedding, "_failed_download", None)
    monkeypatch.delenv(embedding.MODEL_FOLDER_VARIABLE)
    embedding._load_model_from.cache_clear()
    notes = [tmp_path / f"{number}.md" for number in range(5)]
    for note in notes:
        note.write_text(f"Note {note.name}")
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])

    # When they are ingested together
    pipeline = IngestionPipeline(registry, tenant_manager=tenants)
    bundle = await pipeline.ingest([note.as_uri() for note in notes])

    # Then each one is reported with the reason, after a single try
    assert set(bundle.failures) == {note.as_uri() for note in notes}
    assert all("no network" in reason for reason in bundle.failures.values())
    assert len(downloads) == 1


@pytest.mark.asyncio
async def test_a_long_document_is_embedded_in_the_background(tenants, monkeypatch):
    # Given a document with many paragraphs
    text = "\n\n".join(f"Paragraph {number}." for number in range(200))
    embed_texts, calls = embedding.embed_texts, []

    def embed(texts):
        calls.append((threading.current_thread(), len(texts)))
        return embed_texts(texts)

    monkeypatch.setattr(embedding, "embed_texts", embed)

    # When it is ingested
    storage = tenants.get_adapter("default")
    bundle = IngestionBundle(
        uris=["notes://long"], contents={"notes://long": text}, storage=storage
    )
    await MarkdownPlugin(tenants).process_bundle(bundle)

    # Then other work can go on meanwhile, and stop it before the end
    threads, sizes = zip(*calls, strict=True)
    assert threading.current_thread() not in threads
    assert sum(sizes) == 200
    assert max(sizes) < 200
