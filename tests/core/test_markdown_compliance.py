"""
SPEC-012 / STORY-005: MarkdownPlugin compliance.

The existing plugin is brought under mandatory validation without losing
SPEC-011 parent/segment behavior. One test per acceptance criterion, with
inline Given/When/Then structure (project testing standards).

Note: AC-004 (the mandatory-schema guard applied to ALL record types) lives in
``test_submittable_registration.py`` alongside the other registration-guard ACs.
"""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

import pytest

from team_mind_mcp import markdown
from team_mind_mcp.ingestion import IngestionBundle, IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.toolkit import RecordValidationError, write_record


@pytest.fixture
def storage(tmp_path):
    adapter = StorageAdapter(str(tmp_path / "compliance.db"))
    adapter.initialize()
    yield adapter
    adapter.close()


def _rows(adapter: StorageAdapter, sql: str, params: tuple = ()) -> list:
    return adapter._conn.execute(sql, params).fetchall()


# ---------------------------------------------------------------------------
# AC-001: Markdown ingestion still yields parent + segments (SPEC-011 parity)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ac001_ingestion_yields_parent_and_segments(storage, tmp_path, tenants):
    # Given a markdown file with two paragraphs
    md_file = tmp_path / "doc.md"
    md_file.write_text("Paragraph one.\n\nParagraph two.")
    plugin = MarkdownPlugin(tenants)

    # When MarkdownPlugin processes it via the raw path
    bundle = IngestionBundle(uris=[md_file.as_uri()], storage=storage)
    await plugin.process_bundle(bundle)

    # Then exactly one markdown_source parent is written (no parent_id)
    parents = _rows(
        storage,
        "SELECT id FROM documents WHERE record_type = 'markdown_source'",
    )
    assert len(parents) == 1
    parent_id = parents[0][0]
    assert (
        _rows(storage, "SELECT parent_id FROM documents WHERE id = ?", (parent_id,))[0][
            0
        ]
        is None
    )

    # And one markdown_chunk segment per paragraph, each linked by parent_id
    segments = _rows(
        storage,
        (
            "SELECT id, parent_id FROM documents WHERE record_type = 'markdown_chunk' "
            "ORDER BY id"
        ),
    )
    assert len(segments) == 2
    assert all(seg[1] == parent_id for seg in segments)

    # And SPEC-011 parity holds: the parent has NO vector and NO weight row
    assert (
        _rows(storage, "SELECT 1 FROM vec_documents WHERE id = ?", (parent_id,)) == []
    )
    assert (
        _rows(storage, "SELECT 1 FROM doc_weights WHERE doc_id = ?", (parent_id,)) == []
    )

    # And each segment has BOTH a vector and a weight row
    for seg_id, _ in segments:
        assert (
            _rows(storage, "SELECT 1 FROM vec_documents WHERE id = ?", (seg_id,)) != []
        )
        assert (
            _rows(storage, "SELECT 1 FROM doc_weights WHERE doc_id = ?", (seg_id,))
            != []
        )


# ---------------------------------------------------------------------------
# AC-002: Chunk metadata is payload-only (no envelope fields such as `plugin`)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ac002_chunk_metadata_is_payload_only(storage, tmp_path, tenants):
    # Given a markdown file processed by the migrated MarkdownPlugin
    md_file = tmp_path / "notes.md"
    md_file.write_text("Only paragraph.")
    plugin = MarkdownPlugin(tenants)

    # When a chunk is written
    bundle = IngestionBundle(uris=[md_file.as_uri()], storage=storage)
    await plugin.process_bundle(bundle)

    # Then its metadata contains only payload fields (the chunk text)
    import json

    meta_json = _rows(
        storage,
        "SELECT metadata FROM documents WHERE record_type = 'markdown_chunk'",
    )[0][0]
    metadata = json.loads(meta_json)
    assert set(metadata.keys()) == {"chunk"}
    assert metadata["chunk"] == "Only paragraph."

    # And it does NOT contain the envelope field `plugin`
    assert "plugin" not in metadata


# ---------------------------------------------------------------------------
# AC-003: Markdown chunk writes go through validation (same path as any record)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ac003_chunk_writes_go_through_validation(storage, tenants):
    # Given the plugin's real markdown_chunk record type spec
    plugin = MarkdownPlugin(tenants)
    chunk_spec = next(rt for rt in plugin.record_types if rt.name == "markdown_chunk")

    # When a chunk payload that violates the schema (chunk must be a string) is
    # written through the same canonical path the plugin uses (write_record)
    with pytest.raises(RecordValidationError) as exc:
        write_record(
            storage,
            "markdown_chunk",
            {"chunk": 123},  # wrong type
            "file:///bad.md#chunk-0",
            "default",
            spec=chunk_spec,
        )

    # Then the write is rejected by the validation path and nothing is written
    assert exc.value.record_type == "markdown_chunk"
    assert _rows(storage, "SELECT COUNT(*) FROM documents")[0][0] == 0
    assert _rows(storage, "SELECT COUNT(*) FROM vec_documents")[0][0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("record_type", ["markdown_source", "markdown_chunk"])
async def test_ac003_plugin_has_no_unvalidated_write_path(
    storage, tmp_path, monkeypatch, record_type, tenants
):
    # Given the plugin's real specs, with one schema tightened so that whatever
    # the plugin writes for that record type is invalid
    md_file = tmp_path / "doc.md"
    md_file.write_text("Paragraph.")
    specs = MarkdownPlugin(tenants).record_types
    tightened = next(spec for spec in specs if spec.name == record_type)
    tightened.schema["required"] = ["field_the_plugin_never_writes"]
    monkeypatch.setattr(MarkdownPlugin, "record_types", specs)

    # When the plugin itself processes a file
    bundle = IngestionBundle(uris=[md_file.as_uri()], storage=storage)
    events = await MarkdownPlugin(tenants).process_bundle(bundle)

    # Then its own write was rejected, and nothing of the file was stored
    assert events == []
    assert f"'{record_type}' failed validation" in bundle.failures[md_file.as_uri()]
    assert _rows(storage, "SELECT 1 FROM documents") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [sqlite3.OperationalError, KeyboardInterrupt])
async def test_a_file_that_cannot_be_updated_keeps_its_old_version(
    storage, tmp_path, monkeypatch, failure, tenants
):
    # Given an ingested file whose content then changes, and a new file
    md_file = tmp_path / "doc.md"
    md_file.write_text("Old.")
    new_file = tmp_path / "new.md"
    new_file.write_text("New.")
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])
    pipeline = IngestionPipeline(registry, storage=storage)
    await pipeline.ingest([md_file.as_uri()])
    md_file.write_text("One.\n\nTwo.")

    # And an error or an interruption at the second segment of the new content
    real_save = storage.save_payload

    def failing_save(uri, *args, **kwargs):
        if uri.endswith("#chunk-1"):
            raise failure()
        return real_save(uri, *args, **kwargs)

    monkeypatch.setattr(storage, "save_payload", failing_save)

    # When both are ingested
    both = [md_file.as_uri(), new_file.as_uri()]
    if failure is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            await MarkdownPlugin(tenants).process_bundle(
                IngestionBundle(uris=both, storage=storage)
            )
    else:
        bundle = await pipeline.ingest(both)

        # Then the failure is named, and does not stop the new file
        assert "could not be stored" in bundle.failures[md_file.as_uri()]
        assert bundle.stored_uris == [new_file.as_uri()]
        assert ("New.",) in _chunks(storage)

    # Then the old version is whole
    assert ("Old.",) in _chunks(storage)
    assert ("One.",) not in _chunks(storage)

    # When it is ingested once more, without the failure
    monkeypatch.setattr(storage, "save_payload", real_save)
    await pipeline.ingest(both)

    # Then both files are stored whole, once
    assert sorted(_chunks(storage)) == [("New.",), ("One.",), ("Two.",)]


@pytest.mark.asyncio
async def test_a_sent_text_that_cannot_be_stored_leaves_the_old_one(
    storage, monkeypatch, tenants
):
    # Given a text that was sent in, and storage that then fails
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])
    pipeline = IngestionPipeline(registry, storage=storage)
    note = "note://1"
    media_types = {note: "text/markdown"}

    async def send(text):
        return await pipeline.ingest(
            [note], contents={note: text}, declared_media_types=media_types
        )

    await send("Old.")

    def failing_save(*args, **kwargs):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(storage, "save_payload", failing_save)

    # When a new version is sent in
    bundle = await send("New.")

    # Then the sender hears of it, and the old text and its chunk still agree
    assert bundle.failures == {note: "it could not be stored: disk is full"}
    assert _chunks(storage) == [("Old.",)]
    kept = "SELECT json_extract(metadata, '$._sent_text') FROM documents WHERE uri = ?"
    assert _rows(storage, kept, (note,)) == [("Old.",)]


@pytest.mark.asyncio
async def test_a_text_that_another_program_stores_first_is_stored_once(
    storage, monkeypatch, tenants
):
    # Given another program that stores the same text just before this one does
    async def ingest(adapter):
        return await MarkdownPlugin(tenants).process_bundle(
            IngestionBundle(
                uris=["note://1"], contents={"note://1": "Same."}, storage=adapter
            )
        )

    async def ingest_elsewhere():
        other = StorageAdapter(storage.db_path)
        other.initialize()
        await ingest(other)
        other.close()

    begin = storage.transaction

    def begin_too_late():
        monkeypatch.setattr(storage, "transaction", begin)
        with ThreadPoolExecutor() as elsewhere:
            elsewhere.submit(asyncio.run, ingest_elsewhere()).result()
        return begin()

    monkeypatch.setattr(storage, "transaction", begin_too_late)

    # When it is ingested
    events = await ingest(storage)

    # Then there is one copy, and it is the other program's
    assert events == []
    assert _chunks(storage) == [("Same.",)]
    assert len(_rows(storage, "SELECT id FROM documents WHERE uri = 'note://1'")) == 1


@pytest.mark.parametrize(
    "first", [{}, {"contents": {"note://1": "First."}}], ids=["from a file", "sent in"]
)
@pytest.mark.asyncio
async def test_a_text_sent_in_during_a_batch_is_kept(
    storage, tmp_path, monkeypatch, tenants, first
):
    # Given a batch that takes a while, and another program next to it
    (tmp_path / "a.md").write_text("From the file.")
    [uri] = first.get("contents", [(tmp_path / "a.md").as_uri()])
    media_types = {uri: "text/markdown"}
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])
    other = StorageAdapter(storage.db_path)
    other.initialize()
    go_on = storage.let_others_write

    async def send_newer_text():
        monkeypatch.setattr(storage, "let_others_write", go_on)
        await IngestionPipeline(registry, storage=other).ingest(
            [uri], contents={uri: "Newer."}, declared_media_types=media_types
        )

    # When the other program sends in a text for a source that is already stored
    monkeypatch.setattr(storage, "let_others_write", send_newer_text)
    # The other program has its own copy of the plugin, which doesn't wait.
    monkeypatch.setattr(MarkdownPlugin, "_turn_for", lambda *_: nullcontext())
    await IngestionPipeline(registry, storage=storage).ingest(
        [uri], **first, declared_media_types=media_types
    )
    other.close()

    # Then the end of the batch leaves that text in place
    assert _chunks(storage) == [("Newer.",)]
    assert list(storage.read_sent_texts(uri).values()) == ["Newer."]


@pytest.mark.asyncio
async def test_an_older_version_does_not_replace_a_newer_one(
    storage, tmp_path, monkeypatch, tenants
):
    # Given two programs, and a file that is stored in its first version
    file = tmp_path / "a.md"
    file.write_text("First.")
    other = StorageAdapter(storage.db_path)
    other.initialize()
    await _ingest_file(storage, tenants, file)
    file.write_text("Second.")
    embed = markdown.embed_in_background

    async def embed_slowly(chunks):
        # When the file changes, and the other program stores that version first
        monkeypatch.setattr(markdown, "embed_in_background", embed)
        file.write_text("Third.")
        await _ingest_file(other, tenants, file)
        return await embed(chunks)

    monkeypatch.setattr(markdown, "embed_in_background", embed_slowly)
    bundle = await _ingest_file(storage, tenants, file)
    other.close()

    # Then the version that was read before the change is not stored over it
    assert _chunks(storage) == [("Third.",)]
    assert bundle.failures == {}


@pytest.mark.asyncio
async def test_a_file_that_others_keep_storing_is_given_up(
    storage, tmp_path, monkeypatch, tenants
):
    # Given another program that sends in a new text whenever this one is at work
    file = tmp_path / "a.md"
    file.write_text("The file.")
    other = StorageAdapter(storage.db_path)
    other.initialize()
    embed = markdown.embed_in_background
    texts = []

    async def embed_slowly(chunks):
        monkeypatch.setattr(markdown, "embed_in_background", embed)
        texts.append(f"Text {len(texts)}.")
        bundle = IngestionBundle(uris=[file.as_uri()], storage=other)
        bundle.contents = {file.as_uri(): texts[-1]}
        await MarkdownPlugin(tenants).process_bundle(bundle)
        monkeypatch.setattr(markdown, "embed_in_background", embed_slowly)
        return await embed(chunks)

    monkeypatch.setattr(markdown, "embed_in_background", embed_slowly)

    # When the file is ingested
    bundle = await _ingest_file(storage, tenants, file)
    other.close()

    # Then it ends, names the file, and leaves the newest text in place
    assert "other programs keep storing it" in bundle.failures[file.as_uri()]
    assert _chunks(storage) == [(texts[-1],)]


async def _ingest_file(storage, tenants, file):
    """Ingest a file with a Markdown plugin of its own, as another program would."""
    bundle = IngestionBundle(uris=[file.as_uri()], storage=storage)
    await MarkdownPlugin(tenants).process_bundle(bundle)
    return bundle


@pytest.mark.asyncio
async def test_an_unchanged_text_does_not_wait_for_other_writers(storage, tenants):
    # Given a stored text, and another program that is writing
    texts = {"note://1": "Same."}
    bundle = IngestionBundle(uris=list(texts), contents=texts, storage=storage)
    await MarkdownPlugin(tenants).process_bundle(bundle)
    storage._conn.execute("PRAGMA busy_timeout = 0")
    other = sqlite3.connect(storage.db_path)
    other.execute("BEGIN IMMEDIATE")

    # When the text is ingested again
    await MarkdownPlugin(tenants).process_bundle(bundle)
    other.close()

    # Then it is skipped, with nothing to wait for
    assert bundle.failures == {}


@pytest.mark.asyncio
async def test_other_work_goes_on_during_a_batch(storage, tmp_path, tenants):
    # Given a batch of a sent text and two files, and other work that watches it
    files = [tmp_path / "1.md", tmp_path / "2.md"]
    for file in files:
        file.write_text(file.name)
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])
    seen = set()

    async def watch():
        while True:
            stored = _rows(
                storage,
                "SELECT uri, json_extract(metadata, '$._sent_text') FROM documents "
                "WHERE parent_id IS NULL",
            )
            seen.add(tuple(sorted(stored)))
            await asyncio.sleep(0)

    # When the batch is ingested meanwhile
    watching = asyncio.create_task(watch())
    await IngestionPipeline(registry, storage=storage).ingest(
        ["note://1", *(file.as_uri() for file in files)],
        contents={"note://1": "Sent."},
        declared_media_types={"note://1": "text/markdown"},
    )
    watching.cancel()

    # Then the other work got its turn after each source
    assert {0, 1, 2} <= {len(stored) for stored in seen}

    # And it never saw the sent text without the whole of it
    assert not any(("note://1", None) in stored for stored in seen)


def _chunks(storage):
    return _rows(
        storage,
        "SELECT json_extract(metadata, '$.chunk') FROM documents "
        "WHERE record_type = 'markdown_chunk' ORDER BY id",
    )
