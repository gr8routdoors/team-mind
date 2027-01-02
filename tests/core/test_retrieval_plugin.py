"""
SPEC-001 / STORY-005: Document Retrieval Plugin
"""

import json
import re
from pathlib import Path
from typing import Any, NoReturn

import pytest
from files import write_file
from stand_ins import StandInProcessor, open_record_type
from stored import ANY_VECTOR, hide, read_records, save_parent, save_record
from tool_calls import ask

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.plugins import IngestionBundle
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager


def file_reader(name: str) -> StandInProcessor:
    """A plugin that reads files, and stores a ``document`` and a ``summary``."""
    record_types = [open_record_type("document"), open_record_type("summary")]
    return StandInProcessor(name, record_types=record_types)


@pytest.fixture
def retrieval(
    registry: PluginRegistry, tenants: TenantStorageManager
) -> DocumentRetrievalPlugin:
    """Reads back what is stored.

    The plugin "notes" is registered. It reads files as a ``file_reader`` does, and
    callers can submit a ``note`` to it as well.
    """
    record_types = [
        open_record_type("document"),
        open_record_type("note", submittable=True),
    ]
    registry.register(StandInProcessor("notes", record_types=record_types))
    return DocumentRetrievalPlugin(tenants, registry)


async def save_document(
    storage: StorageAdapter,
    uri: str,
    metadata: dict[str, Any] | None = None,
    *,
    plugin: str = "notes",
    record_type: str = "document",
    parent_id: int | None = None,
) -> int:
    """Save what a plugin stored of the file that it read, and return its id."""
    return await save_record(
        storage,
        uri,
        metadata,
        plugin=plugin,
        record_type=record_type,
        parent_id=parent_id,
    )


def delete_file(path: Path) -> None:
    path.unlink()


async def read_all(retrieval: DocumentRetrievalPlugin, uri: str) -> list[Any]:
    """Everything that is read at a URI: texts, and records by their metadata."""
    reply = await retrieval.call_tool("get_full_document", {"uri": uri})
    return [
        json.loads(block.text)["parent"]["metadata"]
        if block.text.startswith("{")
        else block.text
        for block in reply
    ]


# --- Reading one document ---


async def test_a_text_that_a_plugin_keeps_is_read_from_the_record(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    """
    AC-001: Fetches Local DB Markdown
    """
    # Given a record that holds its whole text
    text = "# Embedded Markdown\nThis comes directly from SQLite."
    await save_record(storage, "virtual://in-db-only", {"local_payload": text})

    # When it is read, then that text comes back
    assert await read_all(retrieval, "virtual://in-db-only") == [text]


async def test_a_file_is_read_from_where_it_is(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin, page: Path
) -> None:
    """
    AC-002: Fetches Live File Content via URI Pointer
    """
    # Given a file that was ingested without a copy of its text, and changed since
    await save_document(storage, page.as_uri(), {"author": "test"})
    write_file(page, "This is live file content.")

    # When it is read, then its present text comes back
    assert await read_all(retrieval, page.as_uri()) == ["This is live file content."]


async def test_a_file_that_is_gone_is_an_error(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin, page: Path
) -> None:
    """
    AC-003: Handles Unreachable URI Pointers
    """
    # Given an ingested file that was deleted since
    await save_document(storage, page.as_uri(), {"author": "test"})
    delete_file(page)

    # When it is read, then the error says which file is gone
    gone = f"Document no longer available at {re.escape(page.as_uri())}"
    with pytest.raises(ValueError, match=gone):
        await read_all(retrieval, page.as_uri())


@pytest.mark.parametrize(
    ("plugin", "record_type", "suffix"),
    [
        pytest.param("notes", "note", "", id="a type callers can submit"),
        pytest.param("notes", "document", "#part-1", id="part of a file"),
        pytest.param("removed", "document", "", id="not an ingest plugin"),
    ],
)
async def test_an_address_alone_does_not_make_a_file_readable(
    storage: StorageAdapter,
    retrieval: DocumentRetrievalPlugin,
    page: Path,
    plugin: str,
    record_type: str,
    suffix: str,
) -> None:
    # Given a stored record whose URI happens to lead to a file
    uri = page.as_uri() + suffix
    await save_record(storage, uri, {"n": 1}, plugin=plugin, record_type=record_type)

    # When it is read, then the stored record comes back, not the file
    assert await read_all(retrieval, uri) == [{"n": 1}]


@pytest.mark.parametrize("tool", ["get_full_document", "get_document_segments"])
async def test_a_missing_uri_is_named_in_the_error(
    retrieval: DocumentRetrievalPlugin, tool: str
) -> None:
    with pytest.raises(ValueError, match="uri argument is required"):
        await ask(retrieval, tool)


@pytest.mark.parametrize("tool", ["get_full_document", "get_document_segments"])
async def test_each_tenant_reads_its_own_document(
    tenants: TenantStorageManager, retrieval: DocumentRetrievalPlugin, tool: str
) -> None:
    # Given two tenants with a note under the same URI
    tenants.create_tenant("acme")
    for tenant_id in ("default", "acme"):
        await save_record(
            tenants.get_adapter(tenant_id), "note://1", {"owner": tenant_id}
        )

    # When the note is read for a tenant, or for none
    unstated = await ask(retrieval, tool, uri="note://1")
    acme = await ask(retrieval, tool, uri="note://1", tenant_id="acme")

    # Then the answer is that tenant's own, and the default one's for none
    assert unstated["parent"]["metadata"] == {"owner": "default"}
    assert acme["parent"]["metadata"] == {"owner": "acme"}

    # And a tenant that doesn't exist is an error
    with pytest.raises(ValueError, match="'globex' is not registered"):
        await ask(retrieval, tool, uri="note://1", tenant_id="globex")


# --- Keeping a text that was sent in ---


def metadata_of_all(storage: StorageAdapter) -> list[dict[str, Any]]:
    """The metadata of every record, in the order they were saved."""
    return [record.metadata for record in read_records(storage)]


@pytest.mark.parametrize("newest", ["Second", None], ids=["sent in", "from the source"])
async def test_only_the_text_of_the_last_ingest_is_kept(
    storage: StorageAdapter, newest: str | None
) -> None:
    # Given one URI with a record of one plugin, which keeps a text, and two of
    # another
    await save_document(storage, "note://1", {"by": "first"}, plugin="first")
    for record_type in ("document", "summary"):
        await save_document(
            storage,
            "note://1",
            {"by": "second"},
            plugin="second",
            record_type=record_type,
        )
    storage.keep_sent_text("note://1", "first", "First")

    # When the other plugin ingests the URI, with or without a text
    storage.keep_sent_text("note://1", "second", newest)

    # Then the old text is gone, and a new one is on that plugin's oldest record
    kept = {"_sent_text": newest} if newest else {}
    assert metadata_of_all(storage) == [
        {"by": "first"},
        {"by": "second", **kept},
        {"by": "second"},
    ]


@pytest.mark.parametrize("near", [ANY_VECTOR, None], ids=["vector", "no vector"])
async def test_an_update_in_place_keeps_the_text_that_was_sent_in(
    storage: StorageAdapter, near: list[float] | None
) -> None:
    # Given a record with a text that was sent in
    await save_record(storage, "note://1", {"v": 1})
    storage.keep_sent_text("note://1", "notes", "All of it")

    # When a plugin updates the record
    await save_record(storage, "note://1", {"v": 2}, near=near)

    # Then the record is new, and the text is still there
    kept = {"_sent_text": "All of it"}
    assert metadata_of_all(storage) == [{"v": 2, **kept}]

    # And only a text that the plugin keeps itself takes its place
    await save_record(storage, "note://1", {"local_payload": None})
    assert metadata_of_all(storage) == [{"local_payload": None, **kept}]
    own = {"local_payload": "Shorter"}
    await save_record(storage, "note://1", own)
    assert metadata_of_all(storage) == [own]


async def test_a_plugin_that_stored_nothing_changes_no_text(
    storage: StorageAdapter,
) -> None:
    # Given a text kept with one plugin's record
    await save_document(storage, "note://1", plugin="first")
    storage.keep_sent_text("note://1", "first", "First")

    # When a plugin without a record ingests the URI
    storage.keep_sent_text("note://1", "second", "Second")

    # Then the text is still there
    assert metadata_of_all(storage) == [{"_sent_text": "First"}]


async def test_a_text_that_a_plugin_keeps_itself_is_left_alone(
    storage: StorageAdapter,
) -> None:
    # Given a record in which the plugin keeps its own version of the text
    own = {"local_payload": "Redacted"}
    await save_record(storage, "note://1", own)

    # When the text that was sent in is kept
    storage.keep_sent_text("note://1", "notes", "Full")

    # Then the plugin's version is the only one
    assert metadata_of_all(storage) == [own]


async def send(pipeline: IngestionPipeline, text: str) -> dict[str, str]:
    """Send a text in as ``note://1``, and return the errors of the plugins."""
    bundle = await pipeline.ingest(
        ["note://1"],
        contents={"note://1": text},
        declared_media_types={"note://1": "text/plain"},
    )
    assert bundle
    return bundle.plugin_errors


class StoresThenFails(StandInProcessor):
    """Stores the first text it is given and then breaks, every time."""

    async def process_bundle(self, bundle: IngestionBundle) -> NoReturn:
        assert bundle.storage
        for uri in bundle.uris:
            if not await bundle.storage.documents_at(uri):
                await save_document(bundle.storage, uri, plugin=self.name)
        raise RuntimeError("broken")


async def test_a_plugin_that_fails_loses_no_text(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    retrieval: DocumentRetrievalPlugin,
) -> None:
    # Given a plugin that breaks after storing its first document
    plugin = StoresThenFails("broken", record_types=[open_record_type("document")])
    registry.register(plugin, semantic_types=["*"])

    # When a text is sent to it, and then another, which it doesn't store
    for text in ("Stored", "Not stored"):
        assert await send(pipeline, text) == {"broken": "RuntimeError: broken"}

    # Then the text of the stored document can still be read back
    assert await read_all(retrieval, "note://1") == ["Stored"]


class UpdatesThenFails(StandInProcessor):
    """Updates its record in place, and then can't go on."""

    async def process_bundle(self, bundle: IngestionBundle) -> NoReturn:
        assert bundle.storage
        for uri, text in bundle.contents.items():
            size = {"size": len(text)}
            await save_document(bundle.storage, uri, size, plugin=self.name)
        raise RuntimeError("broken")


async def test_a_plugin_that_fails_after_an_update_leaves_the_new_text(
    registry: PluginRegistry, pipeline: IngestionPipeline, storage: StorageAdapter
) -> None:
    # Given a stored document with the text that was sent in for it
    await save_document(storage, "note://1", plugin="broken")
    storage.keep_sent_text("note://1", "broken", "Stored")

    # When a new text is sent to a plugin that updates the document and then fails
    plugin = UpdatesThenFails("broken", record_types=[open_record_type("document")])
    registry.register(plugin, semantic_types=["*"])
    assert await send(pipeline, "Newer") == {"broken": "RuntimeError: broken"}

    # Then the text is the one that the document was updated from
    assert metadata_of_all(storage) == [{"size": 5, "_sent_text": "Newer"}]


# --- Reading a segment ---


async def test_segments_are_listed_with_their_scores(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given a document with two rated segments and a hidden one
    parent = await save_parent(storage, "note://1", {"title": "A"})
    scores = [4.0, 1.0, -5.0]
    segments = [
        await save_record(
            storage,
            f"note://1#{number}",
            {"n": number},
            parent_id=parent,
            starting_score=score,
        )
        for number, score in enumerate(scores)
    ]
    await hide(storage, segments.pop())

    # When the segments are listed
    listed = await ask(retrieval, "get_document_segments", uri="note://1")

    # Then the document comes with those that aren't hidden, and their average score
    assert listed == {
        "parent": {
            "id": parent,
            "uri": "note://1",
            "plugin": "notes",
            "record_type": "document",
            "metadata": {"title": "A"},
            "aggregate_score": 2.5,
            "segment_count": 2,
            "tombstoned": False,
        },
        "segments": [
            {
                "id": segment,
                "uri": f"note://1#{number}",
                "record_type": "note",
                "metadata": {"n": number},
                "usage_score": scores[number],
            }
            for number, segment in enumerate(segments)
        ],
    }


async def test_segments_come_from_the_oldest_document_that_has_some(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given three documents under one URI, of which the last two have segments
    for plugin in ("flat", "first", "second"):
        by = {"by": plugin}
        parent = await save_parent(storage, "note://1", by, plugin=plugin)
        if plugin != "flat":
            await save_document(
                storage, "note://1#0", by, plugin=plugin, parent_id=parent
            )

    # When the segments are listed
    listed = await ask(retrieval, "get_document_segments", uri="note://1")

    # Then they are those of the older of the two
    assert listed["parent"]["metadata"] == {"by": "first"}
    assert [segment["metadata"] for segment in listed["segments"]] == [{"by": "first"}]


async def test_a_list_of_segments_leaves_out_the_whole_texts(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given a document and a segment that each keep their text
    kept = {"n": 1, "local_payload": "A long text"}
    parent = await save_parent(storage, "note://1", kept)
    await save_document(storage, "note://1#0", kept, parent_id=parent)

    # When the segments are listed, then the texts aren't repeated
    listed = await ask(retrieval, "get_document_segments", uri="note://1")
    for record in (listed["parent"], *listed["segments"]):
        assert record["metadata"] == {"n": 1}


async def test_a_segment_that_keeps_its_text_is_read_on_its_own(
    storage: StorageAdapter,
    registry: PluginRegistry,
    retrieval: DocumentRetrievalPlugin,
) -> None:
    # Given a scanned document that was sent in, two pages of which keep their
    # own text, and one of those has been retracted
    scan = "file:///scan.pdf"
    registry.register(file_reader("scans"))
    parent = await save_parent(storage, scan, plugin="scans")
    pages = [
        await save_record(
            storage, f"{scan}#{number}", metadata, plugin="scans", parent_id=parent
        )
        for number, metadata in enumerate(
            [{"local_payload": "One"}, {}, {"local_payload": "Three"}]
        )
    ]
    await hide(storage, pages[2])
    storage.keep_sent_text(scan, "scans", "Everything")

    # When the pages are read
    read = [await read_all(retrieval, f"{scan}#{number}") for number in range(3)]

    # Then the first gives its own text, and the others that of the document
    assert read == [["One"], ["Everything"], ["Everything"]]


@pytest.mark.parametrize("asked", ["file:///my scan.pdf#1", "file:///my%20scan.pdf#1"])
async def test_a_segment_is_found_however_its_path_is_spelled(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin, asked: str
) -> None:
    # Given a page with its own text, stored under the escaped path
    scan = "file:///my%20scan.pdf"
    parent = await save_parent(storage, scan)
    await save_record(
        storage, f"{scan}#1", {"local_payload": "Page one"}, parent_id=parent
    )

    # When it is read under either spelling, then its text comes back
    assert await read_all(retrieval, asked) == ["Page one"]


async def test_documents_that_share_a_segment_address_are_all_read(
    storage: StorageAdapter,
    registry: PluginRegistry,
    retrieval: DocumentRetrievalPlugin,
    tmp_path: Path,
) -> None:
    # Given two files that each have a segment on one topic, and a note about it
    for name in ("a", "b"):
        registry.register(file_reader(name))
        uri = write_file(tmp_path / f"{name}.md", f"Page {name}")
        parent = await save_parent(storage, uri, plugin=name)
        await save_document(storage, "topic://x", plugin=name, parent_id=parent)
    await save_record(storage, "topic://x", {"n": 1})

    # When the topic is read, then the note comes first, and both files follow
    assert await read_all(retrieval, "topic://x") == [{"n": 1}, "Page a", "Page b"]

    # When one of the files is gone, then the other still comes back
    delete_file(tmp_path / "a.md")
    [note, gone, other] = await read_all(retrieval, "topic://x")
    assert (note, other) == ({"n": 1}, "Page b")
    assert "no longer available" in gone


async def test_all_segments_that_share_an_address_are_read(
    storage: StorageAdapter,
    registry: PluginRegistry,
    retrieval: DocumentRetrievalPlugin,
    page: Path,
) -> None:
    # Given a page with a part that one plugin only pointed to, and another
    # explained twice
    uri = page.as_uri()
    registry.register(file_reader("explainer"))
    pointing = await save_parent(storage, uri)
    await save_document(storage, f"{uri}#0", parent_id=pointing)
    explaining = await save_parent(storage, uri, plugin="explainer")
    for record_type, text in {"document": "First", "summary": "Second"}.items():
        await save_document(
            storage,
            f"{uri}#0",
            {"local_payload": text},
            plugin="explainer",
            record_type=record_type,
            parent_id=explaining,
        )

    # When the part is read, then both explanations come back, and the page
    assert await read_all(retrieval, f"{uri}#0") == ["First", "Second", "Some text."]


async def test_a_part_that_is_not_stored_leads_to_the_whole(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin, page: Path
) -> None:
    # Given a page that was ingested
    await save_document(storage, page.as_uri())

    # When a part of it is read that no plugin stored, then the page comes back
    assert await read_all(retrieval, f"{page.as_uri()}#part") == ["Some text."]


async def test_a_part_never_stands_for_the_whole(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given a text sent in, and a plugin that keeps each part of it under the same
    # address as the whole
    parent = await save_parent(storage, "note://1")
    await save_record(
        storage, "note://1", {"local_payload": "Part 1"}, parent_id=parent
    )
    storage.keep_sent_text("note://1", "notes", "Part 1, part 2")

    # When the address is read, then the whole text comes back
    assert await read_all(retrieval, "note://1") == ["Part 1, part 2"]


# --- Reading everything under an address ---


@pytest.mark.parametrize("uri", ["file:///my scan.pdf", "note://[2026] plan"])
async def test_a_record_stored_under_an_unusual_uri_is_still_found(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin, uri: str
) -> None:
    # Given a record whose URI was kept as the caller wrote it
    await save_record(storage, uri, {"title": "Kept"})

    # When it is read as it is spelled, then it comes back
    assert await read_all(retrieval, uri) == [{"title": "Kept"}]


async def test_the_escaped_spelling_goes_first(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given a file that was ingested under its unescaped path, and then under the
    # escaped one, and a record saved under the unescaped path
    await save_document(storage, "file:///my a.md", {"local_payload": "Old"})
    await save_document(storage, "file:///my%20a.md", {"local_payload": "New"})
    await save_record(storage, "file:///my a.md", {"n": 1})

    # When the path is read as it was spelled
    read = await read_all(retrieval, "file:///my a.md")

    # Then the newer text comes first, and nothing else is hidden
    assert read == ["New", "Old", {"n": 1}]


async def test_everything_stored_under_an_address_is_read(
    storage: StorageAdapter,
    registry: PluginRegistry,
    retrieval: DocumentRetrievalPlugin,
    page: Path,
) -> None:
    # Given a file that two plugins ingested, and three records that were saved
    # under its address, one by a plugin that is gone and one retracted since
    uri = page.as_uri()
    registry.register(file_reader("other_reader"))
    await save_record(storage, uri, {"n": 1})
    await save_record(storage, uri, {"n": 2}, plugin="removed")
    await save_document(storage, uri)
    await save_document(storage, uri, plugin="other_reader")
    wrong = await save_record(storage, uri, {"n": 3}, record_type="claim")
    await hide(storage, wrong)

    # When the address is read, then the file comes first, once, and then each
    # record that still counts
    assert await read_all(retrieval, uri) == ["Some text.", {"n": 1}, {"n": 2}]

    # When the file is gone, then the reply says so, and the records still come back
    delete_file(page)
    [text, *records] = await read_all(retrieval, uri)
    assert "no longer available" in text
    assert records == [{"n": 1}, {"n": 2}]


async def test_records_without_a_text_all_come_back(
    storage: StorageAdapter,
    registry: PluginRegistry,
    retrieval: DocumentRetrievalPlugin,
) -> None:
    # Given two plugins' records under an address that leads nowhere
    registry.register(file_reader("other_reader"))
    await save_document(storage, "service://billing", {"n": 1})
    await save_document(storage, "service://billing", {"n": 2}, plugin="other_reader")

    # When it is read, then both come back
    assert await read_all(retrieval, "service://billing") == [{"n": 1}, {"n": 2}]


async def test_the_text_that_was_sent_goes_before_what_a_plugin_keeps(
    storage: StorageAdapter,
    registry: PluginRegistry,
    retrieval: DocumentRetrievalPlugin,
) -> None:
    # Given an address under which one plugin keeps a version of its own, another
    # keeps something that isn't text, and a third keeps nothing
    for plugin, metadata in (
        ("own_version", {"local_payload": "Older"}),
        ("no_text", {"local_payload": {"pages": 2}}),
        ("nothing", {}),
    ):
        registry.register(file_reader(plugin))
        await save_document(storage, "note://1", metadata, plugin=plugin)

    # When a text is sent to the second, and then to the third
    for plugin in ("no_text", "nothing"):
        storage.keep_sent_text("note://1", plugin, "Sent")

        # Then it comes back once each time, followed by the first one's version
        assert await read_all(retrieval, "note://1") == ["Sent", "Older"]


@pytest.mark.parametrize("holder", ["notes", "removed"])
async def test_a_text_that_was_sent_in_goes_before_the_file(
    storage: StorageAdapter,
    retrieval: DocumentRetrievalPlugin,
    page: Path,
    holder: str,
) -> None:
    # Given a text sent in under a file's address, kept with a record that wasn't
    # ingested from the file
    uri = page.as_uri()
    await save_record(storage, uri, {"n": 1}, plugin=holder)
    await save_document(storage, uri)
    storage.keep_sent_text(uri, holder, "Sent")

    # When the address is read, then the text comes back instead of the file, and so
    # does the record
    assert await read_all(retrieval, uri) == ["Sent", {"n": 1}]


async def test_each_text_that_a_plugin_keeps_comes_back(
    storage: StorageAdapter,
    registry: PluginRegistry,
    retrieval: DocumentRetrievalPlugin,
    page: Path,
) -> None:
    # Given a file, a plugin that points to it, one that keeps two translations of
    # it, one that keeps a translation retracted since, and a note with a text
    uri = page.as_uri()
    registry.register(file_reader("translator"))
    registry.register(file_reader("bad_translator"))
    await save_record(storage, uri, {"local_payload": "A note"})
    wrong = {"local_payload": "Wrong"}
    await hide(
        storage, await save_document(storage, uri, wrong, plugin="bad_translator")
    )
    for record_type, text in {"document": "Un texte.", "summary": "Ein Text."}.items():
        await save_document(
            storage,
            uri,
            {"local_payload": text},
            plugin="translator",
            record_type=record_type,
        )
    await save_document(storage, uri)

    # When the address is read, then the file comes first and nothing is missing
    read = await read_all(retrieval, uri)
    assert read == ["Some text.", "A note", "Un texte.", "Ein Text."]


async def test_a_text_that_is_kept_twice_comes_back_once(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given two records that keep the same text, and one that keeps another
    for record_type, text in {"a": "Same", "b": "Other", "c": "Same"}.items():
        await save_record(
            storage, "note://1", {"local_payload": text}, record_type=record_type
        )

    # When the address is read, then each text comes back once
    assert await read_all(retrieval, "note://1") == ["Same", "Other"]


async def test_a_plugin_that_keeps_the_text_needs_no_source(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given a page that is gone, and a plugin that kept its text and a record of it
    uri = "file:///gone.md"
    text = await save_document(storage, uri, {"local_payload": "Kept"})
    await save_document(storage, uri, {"n": 1}, record_type="summary")

    # When it is read, then both come back, with no word of the page
    assert await read_all(retrieval, uri) == ["Kept", {"n": 1}]

    # When the text is retracted, then the plugin's other record still comes back
    await hide(storage, text)
    assert await read_all(retrieval, uri) == [{"n": 1}]


async def test_a_record_that_borrows_the_reserved_key_is_still_read(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given a record with something that isn't text where a sent-in text would be
    await save_record(storage, "note://1", {"n": 1, "_sent_text": 5})

    # When it is read, then the rest of the record comes back
    assert await read_all(retrieval, "note://1") == [{"n": 1}]


async def test_a_retracted_record_comes_back_only_by_itself(
    storage: StorageAdapter, retrieval: DocumentRetrievalPlugin
) -> None:
    # Given a text that was sent in and retracted since
    sent = await save_document(storage, "topic://x")
    storage.keep_sent_text("topic://x", "notes", "Sent")
    await hide(storage, sent)

    # When it is read, then it still comes back
    assert await read_all(retrieval, "topic://x") == ["Sent"]

    # When another document has a segment at that address
    other = await save_parent(storage, "note://1", {"local_payload": "Whole"})
    await save_document(storage, "topic://x", record_type="summary", parent_id=other)

    # Then only that document comes back
    assert await read_all(retrieval, "topic://x") == ["Whole"]
