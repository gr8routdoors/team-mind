"""
SPEC-005: Idempotent Ingestion with Content Hashing
Stories 001-005
"""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from files import write_file
from stand_ins import StandInProcessor, open_record_type
from stored import read_records, save_parent, save_record

from team_mind_mcp.embedding import content_hash
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.plugins import IngestionContext, IngestProcessor
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import StorageAdapter, StoredVersion

# --- STORY-001: Content Hash & Plugin Version Columns ---


async def test_records_are_looked_up_with_their_hash_and_version(
    storage: StorageAdapter,
) -> None:
    """
    AC-001: Columns Exist on Fresh DB
    AC-002: Saving Stores Hash and Version
    AC-003: Looking Up a Source Returns Matches
    """
    # Given two records under one URI, and one under another
    address = "file:///doc.md"
    first = await save_record(
        storage, address, content_hash="h1", plugin_version="1.0.0"
    )
    second = await save_record(
        storage,
        address,
        record_type="summary",
        content_hash="h2",
        plugin_version="2.0.0",
    )
    await save_record(storage, "file:///other.md", content_hash="h3")

    # When the first URI is looked up
    found = await storage.versions_at(address, "notes")

    # Then both of its records are returned, each with its own hash and version
    assert found == [
        StoredVersion(
            id=first, record_type="note", content_hash="h1", plugin_version="1.0.0"
        ),
        StoredVersion(
            id=second,
            record_type="summary",
            content_hash="h2",
            plugin_version="2.0.0",
        ),
    ]


async def test_looking_up_an_unknown_uri_finds_nothing(storage: StorageAdapter) -> None:
    """AC-004: Looking Up a Source Returns Empty for No Match"""
    assert await storage.versions_at("file:///nope.md", "notes") == []


async def test_a_database_without_hashes_and_versions_gets_them(tmp_path: Path) -> None:
    """AC-005: Migration Adds Columns to Existing DB"""
    # Given a database from before both columns, with a record
    database = tmp_path / "old.sqlite"
    with closing(sqlite3.connect(database)) as old, old:
        old.execute("""
            CREATE TABLE documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uri TEXT NOT NULL,
                plugin TEXT NOT NULL DEFAULT '',
                doctype TEXT NOT NULL DEFAULT '',
                metadata JSON
            )
        """)
        old.execute(
            "INSERT INTO documents (uri, plugin, doctype) "
            "VALUES ('note://1', 'notes', 'note')"
        )

    # When it is opened and a record with both is saved
    storage = StorageAdapter(str(database))
    storage.initialize()
    await save_record(
        storage, record_type="summary", content_hash="h1", plugin_version="1.0.0"
    )
    old, new = await storage.versions_at("note://1", "notes")
    storage.close()

    # Then that one has them, and the old one has none yet
    assert (new.content_hash, new.plugin_version) == ("h1", "1.0.0")
    assert (old.content_hash, old.plugin_version) == (None, "0.0.0")


# --- STORY-002: Plugin Version Property ---


class PlainProcessor(IngestProcessor):
    """Declares nothing but its name."""

    @property
    def name(self) -> str:
        return "plain_processor"


def test_a_plugin_that_declares_no_version_has_the_lowest() -> None:
    """AC-001: Default Version Is 0.0.0"""
    assert PlainProcessor().version == "0.0.0"


# --- STORY-003 and STORY-004: the context that the pipeline gives a processor ---


def register_tracker(
    registry: PluginRegistry, name: str = "tracker", version: str = "1.0.0"
) -> StandInProcessor:
    """Add a processor that keeps the contexts it gets for its records, ``note``s."""
    tracker = StandInProcessor(
        name, version=version, record_types=[open_record_type("note")]
    )
    registry.register(tracker, semantic_types=["*"])
    return tracker


@pytest.fixture
async def stored_page(storage: StorageAdapter, page: Path) -> int:
    """The record that version 1.0.0 of the plugin ``tracker`` made of ``page``."""
    return await save_record(
        storage,
        page.as_uri(),
        plugin="tracker",
        content_hash="old",
        plugin_version="1.0.0",
    )


@pytest.mark.usefixtures("stored_page")
async def test_each_uri_has_a_context_of_its_own(
    registry: PluginRegistry, pipeline: IngestionPipeline, page: Path
) -> None:
    """
    STORY-003 AC-002: New URI Context
    STORY-004 AC-001: Bundle Contains Contexts
    STORY-004 AC-002: Context Generated Per URI
    STORY-004 AC-004: No Existing Docs Means Fresh Context
    """
    # Given a page that a plugin has stored, and two that are new
    known = page.as_uri()
    new = [write_file(page.with_name(name), "New.") for name in ("2.md", "3.md")]
    tracker = register_tracker(registry)

    # When the plugin gets all three
    await pipeline.ingest([known, *new])

    # Then only the context of the first speaks of an update
    [bundle] = tracker.received
    assert bundle.contexts.keys() == {known, *new}
    assert bundle.contexts[known].is_update is True
    for uri in new:
        assert bundle.contexts[uri] == IngestionContext(
            uri=uri,
            is_update=False,
            content_changed=None,
            plugin_version_changed=False,
            previous_doc_ids=[],
            previous_content_hash=None,
            previous_plugin_version=None,
        )


async def test_without_storage_every_source_is_new(
    registry: PluginRegistry, page: Path
) -> None:
    # Given a pipeline that has nowhere to look anything up
    tracker = register_tracker(registry)

    # When the plugin gets a page
    await IngestionPipeline(registry).ingest([page.as_uri()])

    # Then its context knows of nothing before it
    [bundle] = tracker.received
    assert bundle.contexts[page.as_uri()] == IngestionContext(uri=page.as_uri())


@pytest.mark.parametrize(
    ("version", "version_changed"), [("1.0.0", False), ("2.0.0", True)]
)
async def test_the_context_tells_what_the_plugin_stored_before(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    page: Path,
    stored_page: int,
    *,
    version: str,
    version_changed: bool,
) -> None:
    """
    STORY-002 AC-002: Plugin Declares Custom Version
    STORY-003 AC-001: Context Fields
    STORY-003 AC-003 and AC-004: Unchanged and Changed Content Context
    STORY-003 AC-005: Version Changed Context
    """
    # Given a page that version 1.0.0 of a plugin stored with the hash "old"
    tracker = register_tracker(registry, version=version)

    # When this version of the plugin gets the page
    await pipeline.ingest([page.as_uri()])

    # Then its context has all that is known, and says whether the version changed.
    # It leaves comparing the hash to the plugin.
    [bundle] = tracker.received
    assert bundle.contexts[page.as_uri()] == IngestionContext(
        uri=page.as_uri(),
        is_update=True,
        content_changed=None,
        plugin_version_changed=version_changed,
        previous_doc_ids=[stored_page],
        previous_content_hash="old",
        previous_plugin_version="1.0.0",
    )


async def test_each_processor_gets_its_own_history(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    page: Path,
    stored_page: int,
) -> None:
    """STORY-004 AC-003: Multiple Processors Get Independent Contexts"""
    # Given a page that only one of two plugins has stored
    knows = register_tracker(registry, "tracker")
    new = register_tracker(registry, "new")

    # When both get the page
    await pipeline.ingest([page.as_uri()])

    # Then the one sees its earlier record, and the other sees none
    known = knows.received[0].contexts[page.as_uri()]
    fresh = new.received[0].contexts[page.as_uri()]
    assert (known.is_update, known.previous_doc_ids) == (True, [stored_page])
    assert (fresh.is_update, fresh.previous_doc_ids) == (False, [])


# --- STORY-005: MarkdownPlugin Idempotent Optimization ---


@pytest.mark.usefixtures("markdown")
async def test_markdown_skips_unchanged_content(
    storage: StorageAdapter, pipeline: IngestionPipeline, page: Path
) -> None:
    """AC-001: Skips Unchanged Content"""
    # Given an ingested page with two paragraphs
    address = write_file(page, "Paragraph one.\n\nParagraph two.")
    await pipeline.ingest([address])
    before = read_records(storage)
    assert len(before) == 1 + 2

    # When it is ingested again
    bundle = await pipeline.ingest([address])

    # Then nothing is reported, and the same records are stored
    assert bundle is not None
    assert bundle.events == []
    assert read_records(storage) == before


@pytest.mark.usefixtures("markdown")
async def test_markdown_replaces_changed_content(
    storage: StorageAdapter, pipeline: IngestionPipeline, page: Path
) -> None:
    """AC-002: Replaces Changed Content"""
    # Given an ingested page
    await pipeline.ingest([write_file(page, "Original content.")])

    # When its text changes and it is ingested again
    new_text = "Updated content.\n\nNew paragraph."
    bundle = await pipeline.ingest([write_file(page, new_text)])

    # Then only the new text is stored, with its hash
    [source] = read_records(storage, "markdown_source")
    chunks = read_records(storage, "markdown_chunk")
    assert source.content_hash == content_hash(new_text)
    assert [chunk.metadata["chunk"] for chunk in chunks] == [
        "Updated content.",
        "New paragraph.",
    ]

    # And the new records are reported
    assert bundle is not None
    assert [(event.record_type, event.doc_ids) for event in bundle.events] == [
        ("markdown_source", [source.id]),
        ("markdown_chunk", [chunk.id for chunk in chunks]),
    ]


async def test_markdown_reprocesses_on_version_change(
    storage: StorageAdapter,
    pipeline: IngestionPipeline,
    markdown: MarkdownPlugin,
    page: Path,
) -> None:
    """AC-003: Re-processes on Version Change"""
    # Given a page that an older version of the plugin stored, with the same text
    address = write_file(page, "Same content.")
    await save_parent(
        storage,
        address,
        {"source_uri": address, "chunk_count": 1},
        plugin=markdown.name,
        record_type="markdown_source",
        content_hash=content_hash("Same content."),
        plugin_version="0.9.0",
    )

    # When it is ingested again
    await pipeline.ingest([address])

    # Then only records of the current version are stored
    assert [
        (record.record_type, record.plugin_version) for record in read_records(storage)
    ] == [("markdown_source", "1.1.0"), ("markdown_chunk", "1.1.0")]


@pytest.mark.usefixtures("markdown")
async def test_markdown_stores_the_hash_and_its_version(
    storage: StorageAdapter, pipeline: IngestionPipeline, page: Path
) -> None:
    """
    STORY-002 AC-003: Version Stored on Ingestion
    STORY-005 AC-004: Fresh Ingest Works Normally
    """
    # Given a page that was never ingested
    address = write_file(page, "Hello world.")

    # When it is ingested
    await pipeline.ingest([address])

    # Then it is stored with the hash of its text and the plugin's version
    [source] = read_records(storage, "markdown_source")
    [chunk] = read_records(storage, "markdown_chunk")
    assert source.content_hash == content_hash("Hello world.")
    assert (source.plugin_version, chunk.plugin_version) == ("1.1.0", "1.1.0")


@pytest.mark.usefixtures("markdown")
async def test_a_page_asked_for_twice_at_once_is_stored_once_as_it_is_now(
    storage: StorageAdapter,
    pipeline: IngestionPipeline,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a page that changes, and whose old text takes longer to arrive
    versions = iter([("The keys are under the mat.", 0.1), ("The keys are lost.", 0)])

    async def read_page(uri: str, **options: object) -> str:
        del uri, options
        text, seconds = next(versions)
        await asyncio.sleep(seconds)
        return text

    monkeypatch.setattr("team_mind_mcp.markdown.read_source", read_page)

    # When it is ingested twice at the same time
    address = "https://example.com/keys.md"
    await asyncio.gather(pipeline.ingest([address]), pipeline.ingest([address]))

    # Then it is stored once, with the newer text
    [stored] = read_records(storage, "markdown_source")
    assert stored.content_hash == content_hash("The keys are lost.")
