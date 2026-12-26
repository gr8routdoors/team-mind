"""
STORY-005: Document Retrieval Plugin
"""

import json

import pytest
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.server import IngestProcessor, PluginRegistry, RecordTypeSpec
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.storage import StorageAdapter


class _FileReader(IngestProcessor):
    """A plugin that stores where it read each document from."""

    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        schema = {"type": "object"}
        return [RecordTypeSpec("live_doc", "Read from its source.", schema)]

    async def process_bundle(self, bundle):
        return []


class _Reader(_FileReader):
    """One that callers can submit records to as well."""

    def __init__(self) -> None:
        super().__init__("retrieval_test")

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        schema = {"type": "object"}
        note = RecordTypeSpec("note", "Sent in or read.", schema, submittable=True)
        return [*super().record_types, note]


def _registry_with_reader() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(_Reader())
    return registry


@pytest.mark.asyncio
async def test_retrieval_fetches_local_db_markdown(tmp_path):
    """
    AC-001: Fetches Local DB Markdown
    """
    db_path = tmp_path / "test.db"
    storage = StorageAdapter(str(db_path))
    storage.initialize()

    # Given a chunk of data was explicitly ingested with the store_local=True flag
    # We populate the StorageAdapter with a document containing 'local_payload'
    storage.save_payload(
        uri="virtual://in-db-only",
        metadata={
            "local_payload": "# Embedded Markdown\nThis comes directly from SQLite."
        },
        vector=[0.0] * 768,
        plugin="retrieval_test",
        record_type="embedded_doc",
    )
    plugin = DocumentRetrievalPlugin(storage, _registry_with_reader())

    # When the AI client calls get_full_document
    response = await plugin.call_tool(
        "get_full_document", {"uri": "virtual://in-db-only"}
    )

    # Then the ResourceResolver bypasses the network/file-system
    # And fetches the exact JSON document payload directly from the StorageAdapter DB
    assert len(response) == 1
    assert "Embedded Markdown" in response[0].text

    storage.close()


@pytest.mark.asyncio
async def test_retrieval_fetches_live_file_content_via_uri_pointer(tmp_path):
    """
    AC-002: Fetches Live File Content via URI Pointer
    """
    db_path = tmp_path / "test.db"
    storage = StorageAdapter(str(db_path))
    storage.initialize()
    plugin = DocumentRetrievalPlugin(storage, _registry_with_reader())

    # Given an ingested bundle that was stored purely as a Pointer (URI) without duplicating the payload locally
    live_file = tmp_path / "live.md"
    live_file.write_text("This is live file content.")

    storage.save_payload(
        uri=live_file.as_uri(),
        metadata={"author": "test"},  # No local_payload
        vector=[0.0] * 768,
        plugin="retrieval_test",
        record_type="live_doc",
    )

    # When the AI client calls get_full_document
    response = await plugin.call_tool("get_full_document", {"uri": live_file.as_uri()})

    # Then the ResourceResolver successfully accesses the live pointer (e.g., local disk or remote fetch)
    # And streams the live content back to the client
    assert len(response) == 1
    assert response[0].text == "This is live file content."

    storage.close()


@pytest.mark.asyncio
async def test_retrieval_handles_unreachable_uri_pointers(tmp_path):
    """
    AC-003: Handles Unreachable URI Pointers
    """
    db_path = tmp_path / "test.db"
    storage = StorageAdapter(str(db_path))
    storage.initialize()
    plugin = DocumentRetrievalPlugin(storage, _registry_with_reader())

    # Given an AI client requests a URI pointer that has been deleted or moved since ingestion
    missing_file = tmp_path / "deleted.md"
    # Never created so it's missing on disk.
    storage.save_payload(
        uri=missing_file.as_uri(),
        metadata={"author": "test"},
        vector=[0.0] * 768,
        plugin="retrieval_test",
        record_type="live_doc",
    )

    # When the ResourceResolver attempts to fetch the target
    # Then it gracefully catches the 404 or FileNotFoundError
    # And returns a clean MCP Error string indicating the document is no longer available at that Pointer
    with pytest.raises(
        ValueError, match="Document no longer available at file://.*deleted.md"
    ):
        await plugin.call_tool("get_full_document", {"uri": missing_file.as_uri()})

    storage.close()


@pytest.fixture
def storage(tmp_path):
    adapter = StorageAdapter(str(tmp_path / "test.db"))
    adapter.initialize()
    yield adapter
    adapter.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plugin", "record_type", "suffix"),
    [
        ("retrieval_test", "note", ""),
        ("retrieval_test", "live_doc", "#part-1"),
        ("another_plugin", "live_doc", ""),
    ],
    ids=["a type callers can submit", "part of a file", "not an ingest plugin"],
)
async def test_an_address_alone_does_not_make_a_file_readable(
    storage, tmp_path, plugin, record_type, suffix
):
    # Given a stored record whose URI happens to lead to a file
    file = tmp_path / "keys.md"
    file.write_text("From the file")
    uri = file.as_uri() + suffix
    storage.save_payload(uri, {"n": 1}, [0.0] * 768, plugin, record_type)

    # When the record is read
    retrieval = DocumentRetrievalPlugin(storage, _registry_with_reader())
    [reply] = await retrieval.call_tool("get_full_document", {"uri": uri})

    # Then the stored record comes back, not the file
    assert json.loads(reply.text)["parent"]["metadata"] == {"n": 1}


@pytest.mark.asyncio
async def test_segments_come_from_the_oldest_document_that_has_some(storage):
    # Given three documents under one URI, of which the last two have segments
    for plugin in ("flat", "first", "second"):
        parent = storage.save_parent("note://1", plugin, "doc", {"by": plugin})
        if plugin != "flat":
            storage.save_payload(
                "note://1#0", {}, [0.0] * 768, plugin, "part", parent_id=parent
            )

    # When the segments are listed
    retrieval = DocumentRetrievalPlugin(storage, PluginRegistry())
    [reply] = await retrieval.call_tool("get_document_segments", {"uri": "note://1"})

    # Then they are those of the older of the two
    assert json.loads(reply.text)["parent"]["metadata"] == {"by": "first"}


def _metadata_under(storage, uri):
    return [
        storage.get_document_with_segments(doc_id)["parent"]["metadata"]
        for doc_id in storage.find_root_documents(uri)
    ]


@pytest.mark.parametrize("newest", ["Second", None], ids=["sent in", "from the source"])
def test_only_the_text_of_the_last_ingest_is_kept(storage, newest):
    # Given one URI with a record of one plugin, which keeps a text, and two of
    # another
    for plugin in ("first", "second", "second"):
        storage.save_payload("note://1", {"by": plugin}, [0.0] * 768, plugin, "doc")
    storage.keep_sent_text("note://1", "first", "First")

    # When the other plugin ingests the URI, with or without a text
    storage.keep_sent_text("note://1", "second", newest)

    # Then the old text is gone, and a new one is on that plugin's oldest record
    kept = {"_sent_text": newest} if newest else {}
    assert _metadata_under(storage, "note://1") == [
        {"by": "first"},
        {"by": "second", **kept},
        {"by": "second"},
    ]


def test_a_plugin_that_stored_nothing_changes_no_text(storage):
    # Given a text kept with one plugin's record
    storage.save_payload("note://1", {}, [0.0] * 768, "first", "doc")
    storage.keep_sent_text("note://1", "first", "First")

    # When a plugin without a record ingests the URI
    storage.keep_sent_text("note://1", "second", "Second")

    # Then the text is still there
    assert _metadata_under(storage, "note://1") == [{"_sent_text": "First"}]


def test_a_text_that_a_plugin_keeps_itself_is_left_alone(storage):
    # Given a record in which the plugin keeps its own version of the text
    own = {"local_payload": "Redacted"}
    storage.save_payload("note://1", own, [0.0] * 768, "careful", "doc")

    # When the text that was sent in is kept
    storage.keep_sent_text("note://1", "careful", "Full")

    # Then the plugin's version is the only one
    assert _metadata_under(storage, "note://1") == [own]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["get_full_document", "get_document_segments"])
async def test_a_missing_uri_is_named_in_the_error(storage, tool):
    # Given / When a read tool is called without a URI
    retrieval = DocumentRetrievalPlugin(storage, PluginRegistry())

    # Then the error says what is missing
    with pytest.raises(ValueError, match="uri argument is required"):
        await retrieval.call_tool(tool, {})


class _Fails(_Reader):
    """Stores the first text it is given and then breaks, every time."""

    async def process_bundle(self, bundle):
        for uri in bundle.uris:
            if not bundle.storage.find_root_documents(uri):
                bundle.storage.save_payload(uri, {}, [0.0] * 768, self.name, "live_doc")
        raise RuntimeError("broken")


@pytest.mark.asyncio
async def test_a_plugin_that_fails_loses_no_text(storage):
    # Given a plugin that breaks after storing its first document
    registry = PluginRegistry()
    registry.register(_Fails(), semantic_types=["*"])

    # When a text is sent to it, and then another, which it doesn't store
    for text in ("Stored", "Not stored"):
        bundle = await IngestionPipeline(registry, storage).ingest(
            ["note://1"],
            contents={"note://1": text},
            declared_media_types={"note://1": "text/plain"},
        )
        assert bundle.plugin_errors == {"retrieval_test": "RuntimeError: broken"}

    # Then the text of the stored document can still be read back
    retrieval = DocumentRetrievalPlugin(storage, registry)
    [reply] = await retrieval.call_tool("get_full_document", {"uri": "note://1"})
    assert reply.text == "Stored"


@pytest.mark.asyncio
async def test_a_segment_that_keeps_its_text_is_read_on_its_own(storage):
    # Given a scanned document that was sent in, two pages of which keep their
    # own text, and one of those has been retracted
    scan = "file:///scan.pdf"
    parent = storage.save_parent(scan, "scans", "scan", {})
    for page, metadata in enumerate(
        ({"local_payload": "One"}, {}, {"local_payload": "Three"})
    ):
        last = storage.save_payload(
            f"{scan}#{page}", metadata, [0.0] * 768, "scans", "page", parent_id=parent
        )
    storage.update_weight(last, 0, tombstone=True)
    storage.keep_sent_text(scan, "scans", "Everything")

    # When the pages are read
    retrieval = DocumentRetrievalPlugin(storage, PluginRegistry())
    replies = [
        await retrieval.call_tool("get_full_document", {"uri": f"{scan}#{page}"})
        for page in range(3)
    ]

    # Then the first gives its own text, and the others that of the document
    assert [reply.text for [reply] in replies] == ["One", "Everything", "Everything"]


@pytest.mark.asyncio
async def test_the_text_that_was_sent_goes_before_what_a_plugin_keeps(storage):
    # Given an address under which one plugin keeps a version of its own, another
    # keeps something that isn't text, and a text has been sent to a third
    kept = [{"local_payload": "Older"}, {"local_payload": {"pages": 2}}, {}]
    registry = PluginRegistry()
    for plugin, metadata in zip("abc", kept):
        registry.register(_FileReader(plugin))
        storage.save_payload("note://1", metadata, [0.0] * 768, plugin, "live_doc")

    # When the text is sent to the second and the third
    retrieval = DocumentRetrievalPlugin(storage, registry)
    for plugin in "bc":
        storage.keep_sent_text("note://1", plugin, "Sent")

        # Then it can be read back each time
        [reply] = await retrieval.call_tool("get_full_document", {"uri": "note://1"})
        assert reply.text == "Sent"


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["file:///my scan.pdf#1", "file:///my%20scan.pdf#1"])
async def test_a_segment_is_found_however_its_path_is_spelled(storage, asked):
    # Given a page with its own text, stored under the escaped path
    parent = storage.save_parent("file:///my%20scan.pdf", "scans", "scan", {})
    storage.save_payload(
        "file:///my%20scan.pdf#1",
        {"local_payload": "Page one"},
        [0.0] * 768,
        "scans",
        "page",
        parent_id=parent,
    )

    # When it is read under either spelling
    retrieval = DocumentRetrievalPlugin(storage, PluginRegistry())
    [reply] = await retrieval.call_tool("get_full_document", {"uri": asked})

    # Then its text comes back
    assert reply.text == "Page one"


@pytest.mark.asyncio
@pytest.mark.parametrize("uri", ["file:///my scan.pdf", "note://[2026] plan"])
async def test_a_record_stored_under_an_unusual_uri_is_still_found(storage, uri):
    # Given a record whose URI was kept as the caller wrote it
    storage.save_payload(uri, {"title": "Kept"}, [0.0] * 768, "scans", "scan")

    # When it is read as it is spelled
    retrieval = DocumentRetrievalPlugin(storage, PluginRegistry())
    [reply] = await retrieval.call_tool("get_full_document", {"uri": uri})

    # Then it comes back
    assert json.loads(reply.text)["parent"]["metadata"] == {"title": "Kept"}


@pytest.mark.asyncio
async def test_the_escaped_spelling_goes_first(storage):
    # Given an old entry under an unescaped path, and a newer one
    for uri, text in (("file:///my a.md", "Old"), ("file:///my%20a.md", "New")):
        storage.save_payload(uri, {"local_payload": text}, [0.0] * 768, "p", "doc")

    # When the path is read as it was spelled
    retrieval = DocumentRetrievalPlugin(storage, PluginRegistry())
    [reply] = await retrieval.call_tool("get_full_document", {"uri": "file:///my a.md"})

    # Then the newer one answers
    assert reply.text == "New"


@pytest.mark.asyncio
async def test_everything_stored_under_an_address_is_read(storage, tmp_path):
    # Given a file that two plugins ingested, and two records that were saved
    # under its address, one by a plugin that has been removed since
    page = tmp_path / "page.md"
    page.write_text("The page")
    uri = page.as_uri()
    registry = _registry_with_reader()
    registry.register(_FileReader("other_reader"))
    for plugin, record_type, metadata in (
        ("retrieval_test", "note", {"n": 1}),
        ("removed_plugin", "note", {"n": 2}),
        ("retrieval_test", "live_doc", {}),
        ("other_reader", "live_doc", {}),
    ):
        storage.save_payload(uri, metadata, [0.0] * 768, plugin, record_type)
    retrieval = DocumentRetrievalPlugin(storage, registry)

    # When the address is read
    [text, *records] = await retrieval.call_tool("get_full_document", {"uri": uri})

    # Then the file comes first, once, and then each record
    assert text.text == "The page"
    stored = [json.loads(record.text)["parent"]["metadata"] for record in records]
    assert stored == [{"n": 1}, {"n": 2}]

    # When the file is gone
    page.unlink()
    [text, *still] = await retrieval.call_tool("get_full_document", {"uri": uri})

    # Then the reply says so, and the records still come back
    assert "no longer available" in text.text
    assert still == records
