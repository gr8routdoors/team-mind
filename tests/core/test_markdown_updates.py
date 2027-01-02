"""How the Markdown plugin replaces a stored version of a source with a new one.

The new version is stored whole or not at all, and an older one never replaces it.
That holds when storing fails, and when another program stores the same source.
"""

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest
from files import write_file
from ingesting import another_program_writing, ingest
from stored import rate, read_records, read_weight, save_parent

from team_mind_mcp.embedding import content_hash, embed_in_background
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.ingestion_report import IngestionOutcome
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.plugins import IngestionBundle
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import (
    SENT_TEXT,
    DocumentDraft,
    RecordDraft,
    Revision,
    SavedSource,
    SourceDraft,
)
from team_mind_mcp.storage.sqlite import writes
from team_mind_mcp.storage.sqlite.data_file import DataFile
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage

NOTE = "note://1"

pytestmark = pytest.mark.usefixtures("markdown")


def read_chunks(records: SqliteRecordStore) -> list[str]:
    """The text of every stored chunk, oldest first."""
    chunks = read_records(records, "markdown_chunk")
    return [chunk.metadata["chunk"] for chunk in chunks]


def while_embedding(
    monkeypatch: pytest.MonkeyPatch, meanwhile: Callable[[], Awaitable[object]]
) -> None:
    """Let something else happen whenever this program embeds the chunks of a text."""
    name = "team_mind_mcp.source_records.embed_in_background"

    async def embed_slowly(chunks: list[str]) -> list[list[float]]:
        with monkeypatch.context() as others:
            others.setattr(name, embed_in_background)
            await meanwhile()
        return await embed_in_background(chunks)

    monkeypatch.setattr(name, embed_slowly)


# --- A new version ---


async def test_a_chunk_keeps_its_feedback_in_a_new_version(
    records: SqliteRecordStore, pipeline: IngestionPipeline
) -> None:
    # Given a text of which only the second paragraph is rated
    await ingest(pipeline, sent={NOTE: "One.\n\nTwo."})
    _, rated = read_records(records, "markdown_chunk")
    await rate(records, rated.id, 3, reason="clear")
    rating = read_weight(records, rated.id)

    # When a paragraph is added above it
    await ingest(pipeline, sent={NOTE: "New.\n\nOne.\n\nTwo."})

    # Then that paragraph has the rating, and no other one does
    chunks = read_records(records, "markdown_chunk")
    scores = {
        chunk.metadata["chunk"]: read_weight(records, chunk.id).usage_score
        for chunk in chunks
    }
    assert scores == {"New.": 0, "One.": 0, "Two.": rating.usage_score}
    assert read_weight(records, chunks[-1].id).signal_count == 1

    # And the reason for it is about the new record
    [entry] = await records.feedback_at([NOTE], limit=5)
    assert (entry.record_id, entry.reason) == (chunks[-1].id, "clear")


async def test_a_newer_text_waits_for_the_older_one(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a text that takes long to embed
    newer: list[asyncio.Task[IngestionOutcome]] = []

    async def send_newer_text() -> None:
        task = asyncio.create_task(ingest(pipeline, sent={NOTE: "Newer."}))
        newer.append(task)
        await asyncio.wait(newer, timeout=0.1)

    while_embedding(monkeypatch, send_newer_text)

    # When a newer one is sent in meanwhile
    await ingest(pipeline, sent={NOTE: "Older."})
    await asyncio.gather(*newer)

    # Then the newer one is stored last
    assert read_chunks(records) == ["Newer."]


# --- Storing fails ---


def fail_at(monkeypatch: pytest.MonkeyPatch, uri: str, failure: BaseException) -> None:
    """Let the storage fail when a record with this URI is saved."""
    add_document = writes.add_document

    def add_or_fail(
        connection: sqlite3.Connection,
        draft: DocumentDraft | RecordDraft,
        parent_id: int | None = None,
    ) -> int:
        if draft.key.uri == uri:
            raise failure
        return add_document(connection, draft, parent_id)

    monkeypatch.setattr(writes, "add_document", add_or_fail)


async def test_a_page_that_cannot_be_stored_keeps_its_old_version(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    page: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an ingested page that then changes, and a new page
    uri = write_file(page, "Old.")
    await ingest(pipeline, uri)
    write_file(page, "One.\n\nTwo.")
    new_uri = write_file(page.with_name("new.md"), "New.")

    # When both are ingested, and the disk is full at the second chunk of the first
    with monkeypatch.context() as full_disk:
        error = sqlite3.OperationalError("disk is full")
        fail_at(full_disk, f"{uri}#chunk-1", error)
        outcome = await ingest(pipeline, uri, new_uri)

    # Then the failure is named, the old version is whole, and the new page is stored
    assert outcome.failures == {uri: "it could not be stored: disk is full"}
    assert outcome.stored_uris == [new_uri]
    assert read_chunks(records) == ["Old.", "New."]

    # And when they are ingested without the failure, then both are stored once
    await ingest(pipeline, uri, new_uri)
    assert read_chunks(records) == ["New.", "One.", "Two."]


async def test_an_interruption_leaves_the_old_version(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    page: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an ingested page that then changes
    uri = write_file(page, "Old.")
    await ingest(pipeline, uri)
    write_file(page, "One.\n\nTwo.")

    # When someone stops the program at the second chunk. The plugin is called
    # directly, since an interruption of a pipeline would also stop the test.
    bundle = IngestionBundle(uris=[uri], records=records)
    with monkeypatch.context() as stop:
        fail_at(stop, f"{uri}#chunk-1", KeyboardInterrupt())
        with pytest.raises(KeyboardInterrupt):
            await markdown.process_bundle(bundle)

    # Then the old version is whole
    assert read_chunks(records) == ["Old."]

    # And when the page is ingested later, then the new one is
    await ingest(pipeline, uri)
    assert read_chunks(records) == ["One.", "Two."]


async def test_a_sent_text_that_cannot_be_stored_leaves_the_old_one(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a text that was sent in, and a disk that is full by now
    await ingest(pipeline, sent={NOTE: "Old."})
    error = sqlite3.OperationalError("disk is full")
    fail_at(monkeypatch, f"{NOTE}#chunk-0", error)

    # When a new version is sent in
    outcome = await ingest(pipeline, sent={NOTE: "New."})

    # Then the sender hears of it, and the old text and its chunk still agree
    assert outcome.failures == {NOTE: "it could not be stored: disk is full"}
    assert read_chunks(records) == ["Old."]
    assert await records.sent_texts_at(NOTE) == {markdown.name: "Old."}


# --- Another program stores the same source ---


@pytest.fixture
async def other_storage(storage: SqliteStorage) -> AsyncIterator[SqliteStorage]:
    """The same databases as in ``storage``, as another program has them open."""
    same_folder = SqliteStorage(storage.folder)
    await same_folder.open()
    yield same_folder
    await same_folder.close()


@pytest.fixture
def other_program(other_storage: SqliteStorage) -> IngestionPipeline:
    """The pipeline of that program, with a Markdown plugin of its own."""
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(other_storage), semantic_types=["*"])
    return IngestionPipeline(registry, storage=other_storage)


async def test_a_text_that_another_program_stores_first_is_stored_once(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    other_storage: SqliteStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given another program that stores the same text just before this one does
    replace_source = SqliteRecordStore.replace_source
    its_records: list[int] = []

    async def replace_too_late(
        records: SqliteRecordStore, source: SourceDraft, *, replacing: Revision
    ) -> SavedSource:
        monkeypatch.setattr(SqliteRecordStore, "replace_source", replace_source)
        its_records.append(
            await save_parent(
                await other_storage.records_of("default"),
                NOTE,
                plugin=markdown.name,
                record_type="markdown_source",
                content_hash=content_hash("Same."),
                plugin_version=markdown.version,
            )
        )
        return await replace_source(records, source, replacing=replacing)

    monkeypatch.setattr(SqliteRecordStore, "replace_source", replace_too_late)

    # When it is ingested
    outcome = await ingest(pipeline, sent={NOTE: "Same."})

    # Then the other program's record is the only one
    assert outcome.unchanged_uris == [NOTE]
    assert [record.id for record in read_records(records)] == its_records


async def test_a_text_that_was_sent_in_goes_on_top_of_another_programs(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    other_program: IngestionPipeline,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given another program that stores another text meanwhile, which is then rated
    async def store_and_rate() -> None:
        await ingest(other_program, sent={NOTE: "One.\n\nTwo."})
        _, two = read_records(records, "markdown_chunk")
        await rate(records, two.id, 4)

    while_embedding(monkeypatch, store_and_rate)

    # When a text is sent in
    outcome = await ingest(pipeline, sent={NOTE: "Two.\n\nThree."})

    # Then it is stored in place of the other one, and has the rating
    assert outcome.stored_uris == [NOTE]
    assert read_chunks(records) == ["Two.", "Three."]
    assert await records.sent_texts_at(NOTE) == {markdown.name: "Two.\n\nThree."}
    two, three = read_records(records, "markdown_chunk")
    assert read_weight(records, two.id).signal_count == 1
    assert read_weight(records, three.id).signal_count == 0


@pytest.mark.parametrize("sent", [None, "First."], ids=["from a file", "sent in"])
async def test_a_text_sent_in_during_a_batch_is_kept(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    other_program: IngestionPipeline,
    page: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: str | None,
) -> None:
    # Given a batch that lets another program write after each source
    uri = page.as_uri()
    let_others_write = DataFile.let_others_write

    async def send_newer_text(_: DataFile) -> None:
        monkeypatch.setattr(DataFile, "let_others_write", let_others_write)
        await ingest(other_program, sent={uri: "Newer."})

    monkeypatch.setattr(DataFile, "let_others_write", send_newer_text)

    # When that program sends in a text for a source that is already stored
    await ingest(pipeline, sent={uri: sent})

    # Then the end of the batch leaves that text in place
    assert read_chunks(records) == ["Newer."]
    assert await records.sent_texts_at(uri) == {markdown.name: "Newer."}


async def test_an_older_version_does_not_replace_a_newer_one(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    other_program: IngestionPipeline,
    page: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a stored page that has changed
    uri = write_file(page, "First.")
    await ingest(pipeline, uri)
    write_file(page, "Second.")

    # When it changes again after this program read it, and another program stores
    # that version first
    async def store_third_version() -> None:
        write_file(page, "Third.")
        await ingest(other_program, uri)

    while_embedding(monkeypatch, store_third_version)
    outcome = await ingest(pipeline, uri)

    # Then the version that was read before the change is not stored over it
    assert read_chunks(records) == ["Third."]
    assert outcome.failures == {}


async def test_a_file_that_others_keep_storing_is_given_up(
    records: SqliteRecordStore,
    pipeline: IngestionPipeline,
    other_program: IngestionPipeline,
    page: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given another program that sends in a new text whenever this one is at work
    uri = page.as_uri()
    texts: list[str] = []

    async def send_another_text() -> None:
        texts.append(f"Text {len(texts)}.")
        await ingest(other_program, sent={uri: texts[-1]})

    while_embedding(monkeypatch, send_another_text)

    # When the file is ingested
    outcome = await ingest(pipeline, uri)

    # Then it ends, names the file, and leaves the newest text in place
    assert "other programs keep storing it" in outcome.failures[uri]
    assert read_chunks(records) == [texts[-1]]


async def test_an_unchanged_text_does_not_wait_for_other_writers(
    records: SqliteRecordStore, pipeline: IngestionPipeline
) -> None:
    # Given a stored text
    await ingest(pipeline, sent={NOTE: "Same."})

    # When it is ingested again while another program is writing
    with another_program_writing(records):
        outcome = await ingest(pipeline, sent={NOTE: "Same."})

    # Then it is skipped, with nothing to wait for
    assert outcome.unchanged_uris == [NOTE]


async def test_other_work_goes_on_during_a_batch(
    records: SqliteRecordStore, pipeline: IngestionPipeline, page: Path
) -> None:
    # Given a batch of two files and a sent text, and other work that watches it
    files = [write_file(page.with_name(name), name) for name in ("1.md", "2.md")]
    texts_by_time: list[dict[str, str | None]] = []

    async def watch() -> None:
        while True:
            sources = read_records(records, "markdown_source")
            texts = {source.uri: source.metadata.get(SENT_TEXT) for source in sources}
            texts_by_time.append(texts)
            await asyncio.sleep(0)

    # When the batch is ingested meanwhile
    watching = asyncio.create_task(watch())
    await ingest(pipeline, sent={NOTE: "Sent.", files[0]: None, files[1]: None})
    watching.cancel()

    # Then the other work got its turn after each source
    assert {0, 1, 2} <= {len(texts) for texts in texts_by_time}

    # And it never saw the sent text without the whole of it
    assert {texts[NOTE] for texts in texts_by_time if texts} == {"Sent."}
