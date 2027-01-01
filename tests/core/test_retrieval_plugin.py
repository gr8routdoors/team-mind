"""
STORY-005: Document Retrieval Plugin
"""

import json

import pytest

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.server import IngestProcessor, PluginRegistry, RecordTypeSpec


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
async def test_retrieval_fetches_local_db_markdown(tmp_path, tenants):
    """
    AC-001: Fetches Local DB Markdown
    """
    storage = tenants.get_adapter("default")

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
    plugin = DocumentRetrievalPlugin(tenants, _registry_with_reader())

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
async def test_retrieval_fetches_live_file_content_via_uri_pointer(tmp_path, tenants):
    """
    AC-002: Fetches Live File Content via URI Pointer
    """
    storage = tenants.get_adapter("default")
    plugin = DocumentRetrievalPlugin(tenants, _registry_with_reader())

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
async def test_retrieval_handles_unreachable_uri_pointers(tmp_path, tenants):
    """
    AC-003: Handles Unreachable URI Pointers
    """
    storage = tenants.get_adapter("default")
    plugin = DocumentRetrievalPlugin(tenants, _registry_with_reader())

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
def storage(tenants):
    return tenants.get_adapter("default")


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
    storage, tmp_path, plugin, record_type, suffix, tenants
):
    # Given a stored record whose URI happens to lead to a file
    file = tmp_path / "keys.md"
    file.write_text("From the file")
    uri = file.as_uri() + suffix
    storage.save_payload(uri, {"n": 1}, [0.0] * 768, plugin, record_type)

    # When the record is read
    retrieval = DocumentRetrievalPlugin(tenants, _registry_with_reader())
    [reply] = await retrieval.call_tool("get_full_document", {"uri": uri})

    # Then the stored record comes back, not the file
    assert json.loads(reply.text)["parent"]["metadata"] == {"n": 1}


@pytest.mark.asyncio
async def test_segments_come_from_the_oldest_document_that_has_some(storage, tenants):
    # Given three documents under one URI, of which the last two have segments
    for plugin in ("flat", "first", "second"):
        parent = storage.save_parent("note://1", plugin, "doc", {"by": plugin})
        if plugin != "flat":
            storage.save_payload(
                "note://1#0", {}, [0.0] * 768, plugin, "part", parent_id=parent
            )

    # When the segments are listed
    retrieval = DocumentRetrievalPlugin(tenants, PluginRegistry())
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


@pytest.mark.parametrize("with_vector", [True, False])
def test_an_update_in_place_keeps_the_text_that_was_sent_in(storage, with_vector):
    # Given a record with a text that was sent in
    vector = [0.0] * 768
    doc_id = storage.save_payload("note://1", {"v": 1}, vector, "notes", "doc")
    storage.keep_sent_text("note://1", "notes", "All of it")

    # When a plugin updates the record
    if with_vector:
        storage.update_payload(doc_id, {"v": 2}, vector)
    else:
        storage.update_metadata(doc_id, {"v": 2})

    # Then the record is new, and the text is still there
    kept = {"_sent_text": "All of it"}
    assert _metadata_under(storage, "note://1") == [{"v": 2, **kept}]

    # And only a text that the plugin keeps itself takes its place
    storage.update_payload(doc_id, {"local_payload": None}, vector)
    assert _metadata_under(storage, "note://1") == [{"local_payload": None, **kept}]
    own = {"local_payload": "Shorter"}
    storage.update_payload(doc_id, own, vector)
    assert _metadata_under(storage, "note://1") == [own]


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
async def test_a_missing_uri_is_named_in_the_error(storage, tool, tenants):
    # Given / When a read tool is called without a URI
    retrieval = DocumentRetrievalPlugin(tenants, PluginRegistry())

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
async def test_a_plugin_that_fails_loses_no_text(storage, tenants):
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
    retrieval = DocumentRetrievalPlugin(tenants, registry)
    [reply] = await retrieval.call_tool("get_full_document", {"uri": "note://1"})
    assert reply.text == "Stored"


class _UpdatesThenFails(_Reader):
    """Updates its record in place, and then can't go on."""

    async def process_bundle(self, bundle):
        for uri, text in bundle.contents.items():
            [stored] = bundle.storage.lookup_existing_docs(uri, self.name, "live_doc")
            bundle.storage.update_metadata(stored["id"], {"size": len(text)})
        raise RuntimeError("broken")


@pytest.mark.asyncio
async def test_a_plugin_that_fails_after_an_update_leaves_the_new_text(storage):
    # Given a stored document with the text that was sent in for it
    storage.save_payload("note://1", {}, [0.0] * 768, "retrieval_test", "live_doc")
    storage.keep_sent_text("note://1", "retrieval_test", "Stored")

    # When a new text is sent to a plugin that updates the document and then fails
    registry = PluginRegistry()
    registry.register(_UpdatesThenFails(), semantic_types=["*"])
    await IngestionPipeline(registry, storage=storage).ingest(
        ["note://1"],
        contents={"note://1": "Newer"},
        declared_media_types={"note://1": "text/plain"},
    )

    # Then the text is the one that the document was updated from
    assert _metadata_under(storage, "note://1") == [{"size": 5, "_sent_text": "Newer"}]


@pytest.mark.asyncio
async def test_a_segment_that_keeps_its_text_is_read_on_its_own(storage, tenants):
    # Given a scanned document that was sent in, two pages of which keep their
    # own text, and one of those has been retracted
    scan = "file:///scan.pdf"
    registry = PluginRegistry()
    registry.register(_FileReader("scans"))
    parent = storage.save_parent(scan, "scans", "live_doc", {})
    for page, metadata in enumerate(
        ({"local_payload": "One"}, {}, {"local_payload": "Three"})
    ):
        last = storage.save_payload(
            f"{scan}#{page}", metadata, [0.0] * 768, "scans", "page", parent_id=parent
        )
    storage.update_weight(last, 0, tombstone=True)
    storage.keep_sent_text(scan, "scans", "Everything")

    # When the pages are read
    retrieval = DocumentRetrievalPlugin(tenants, registry)
    replies = [
        await retrieval.call_tool("get_full_document", {"uri": f"{scan}#{page}"})
        for page in range(3)
    ]

    # Then the first gives its own text, and the others that of the document
    assert [reply.text for [reply] in replies] == ["One", "Everything", "Everything"]


@pytest.mark.asyncio
async def test_the_text_that_was_sent_goes_before_what_a_plugin_keeps(storage, tenants):
    # Given an address under which one plugin keeps a version of its own, another
    # keeps something that isn't text, and a text has been sent to a third
    kept = [{"local_payload": "Older"}, {"local_payload": {"pages": 2}}, {}]
    registry = PluginRegistry()
    for plugin, metadata in zip("abc", kept):
        registry.register(_FileReader(plugin))
        storage.save_payload("note://1", metadata, [0.0] * 768, plugin, "live_doc")

    # When the text is sent to the second and the third
    retrieval = DocumentRetrievalPlugin(tenants, registry)
    for plugin in "bc":
        storage.keep_sent_text("note://1", plugin, "Sent")

        # Then it comes back once each time, followed by the first one's version
        reply = await retrieval.call_tool("get_full_document", {"uri": "note://1"})
        assert [block.text for block in reply] == ["Sent", "Older"]


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["file:///my scan.pdf#1", "file:///my%20scan.pdf#1"])
async def test_a_segment_is_found_however_its_path_is_spelled(storage, asked, tenants):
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
    retrieval = DocumentRetrievalPlugin(tenants, PluginRegistry())
    [reply] = await retrieval.call_tool("get_full_document", {"uri": asked})

    # Then its text comes back
    assert reply.text == "Page one"


@pytest.mark.asyncio
@pytest.mark.parametrize("uri", ["file:///my scan.pdf", "note://[2026] plan"])
async def test_a_record_stored_under_an_unusual_uri_is_still_found(
    storage, uri, tenants
):
    # Given a record whose URI was kept as the caller wrote it
    storage.save_payload(uri, {"title": "Kept"}, [0.0] * 768, "scans", "scan")

    # When it is read as it is spelled
    retrieval = DocumentRetrievalPlugin(tenants, PluginRegistry())
    [reply] = await retrieval.call_tool("get_full_document", {"uri": uri})

    # Then it comes back
    assert json.loads(reply.text)["parent"]["metadata"] == {"title": "Kept"}


@pytest.mark.asyncio
async def test_the_escaped_spelling_goes_first(tenants, storage):
    # Given a file that was ingested under its unescaped path, and then under the
    # escaped one, and a record saved under the unescaped path
    for uri, text in (("file:///my a.md", "Old"), ("file:///my%20a.md", "New")):
        _save(storage, uri, "retrieval_test", "live_doc", {"local_payload": text})
    _save(storage, "file:///my a.md", "retrieval_test", "note", {"n": 1})

    # When the path is read as it was spelled
    answers = await _read_all(tenants, _registry_with_reader(), "file:///my a.md")

    # Then the newer text comes first, and nothing else is hidden
    assert answers == ["New", "Old", {"n": 1}]


async def _read_all(tenants, registry, uri: str) -> list[str]:
    """Return each block of the reply for a URI, a record as its metadata."""
    retrieval = DocumentRetrievalPlugin(tenants, registry)
    reply = await retrieval.call_tool("get_full_document", {"uri": uri})
    return [
        json.loads(block.text)["parent"]["metadata"]
        if block.text.startswith("{")
        else block.text
        for block in reply
    ]


def _save(storage, uri, plugin, record_type, metadata, **options) -> int:
    vector = [0.0] * 768
    return storage.save_payload(uri, metadata, vector, plugin, record_type, **options)


@pytest.mark.asyncio
async def test_everything_stored_under_an_address_is_read(tenants, storage, tmp_path):
    # Given a file that two plugins ingested, and three records that were saved
    # under its address, one by a plugin that is gone and one retracted since
    page = tmp_path / "page.md"
    page.write_text("The page")
    uri = page.as_uri()
    registry = _registry_with_reader()
    registry.register(_FileReader("other_reader"))
    _save(storage, uri, "retrieval_test", "note", {"n": 1})
    _save(storage, uri, "removed_plugin", "note", {"n": 2})
    _save(storage, uri, "retrieval_test", "live_doc", {})
    _save(storage, uri, "other_reader", "live_doc", {})
    retracted = _save(storage, uri, "retrieval_test", "note", {"n": 3})
    storage.update_weight(retracted, 0, tombstone=True)

    # When the address is read
    answers = await _read_all(tenants, registry, uri)

    # Then the file comes first, once, and then each record that still counts
    assert answers == ["The page", {"n": 1}, {"n": 2}]

    # When the file is gone
    page.unlink()
    [text, *records] = await _read_all(tenants, registry, uri)

    # Then the reply says so, and the records still come back
    assert "no longer available" in text
    assert records == [{"n": 1}, {"n": 2}]


@pytest.mark.asyncio
async def test_records_without_a_text_all_come_back(tenants, storage):
    # Given two plugins' records under an address that leads nowhere
    registry = _registry_with_reader()
    registry.register(_FileReader("other_reader"))
    _save(storage, "service://billing", "retrieval_test", "live_doc", {"n": 1})
    _save(storage, "service://billing", "other_reader", "live_doc", {"n": 2})

    # When it is read, then both come back
    answers = await _read_all(tenants, registry, "service://billing")
    assert answers == [{"n": 1}, {"n": 2}]


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["retrieval_test", "removed_plugin"])
async def test_a_text_that_was_sent_in_goes_before_the_file(
    tenants, storage, tmp_path, holder
):
    # Given a text sent in under a file's address, kept with a record that wasn't
    # ingested from the file
    page = tmp_path / "page.md"
    page.write_text("Never ingested")
    uri = page.as_uri()
    _save(storage, uri, holder, "note", {"n": 1})
    _save(storage, uri, "retrieval_test", "live_doc", {})
    storage.keep_sent_text(uri, holder, "Sent")

    # When the address is read
    answers = await _read_all(tenants, _registry_with_reader(), uri)

    # Then the text comes back instead of the file, and so does the record
    assert answers == ["Sent", {"n": 1}]


@pytest.mark.asyncio
async def test_documents_that_share_a_segment_address_are_all_read(
    tenants, storage, tmp_path
):
    # Given two files that each have a segment on one topic, and a note about it
    registry = _registry_with_reader()
    for name in ("a", "b"):
        page = tmp_path / f"{name}.md"
        page.write_text(f"Page {name}")
        uri, plugin = page.as_uri(), "retrieval_test"
        parent = storage.save_parent(uri, plugin, "live_doc", {})
        _save(storage, "topic://x", plugin, "live_doc", {}, parent_id=parent)
    _save(storage, "topic://x", "retrieval_test", "note", {"n": 1})

    # When the topic is read, then the note comes first, and both files follow
    answers = await _read_all(tenants, registry, "topic://x")
    assert answers == [{"n": 1}, "Page a", "Page b"]

    # When one of the files is gone, then the other still comes back
    (tmp_path / "a.md").unlink()
    [note, gone, page] = await _read_all(tenants, registry, "topic://x")
    assert (note, page) == ({"n": 1}, "Page b")
    assert "no longer available" in gone


@pytest.mark.asyncio
async def test_a_part_never_stands_for_the_whole(tenants, storage):
    # Given a text sent in, and a plugin that keeps each part of it under the same
    # address as the whole
    parent = storage.save_parent("note://1", "retrieval_test", "live_doc", {})
    part = {"local_payload": "Part 1"}
    _save(storage, "note://1", "retrieval_test", "live_doc", part, parent_id=parent)
    storage.keep_sent_text("note://1", "retrieval_test", "Part 1, part 2")

    # When the address is read, then the whole text comes back
    answers = await _read_all(tenants, _registry_with_reader(), "note://1")
    assert answers == ["Part 1, part 2"]


@pytest.mark.asyncio
async def test_each_text_that_a_plugin_keeps_comes_back(tenants, storage, tmp_path):
    # Given a file, a plugin that points to it, one that keeps two translations of
    # it, one that keeps a translation retracted since, and a note with a text
    page = tmp_path / "page.md"
    page.write_text("The page")
    uri = page.as_uri()
    registry = _registry_with_reader()
    for plugin in ("translator", "bad_translator"):
        registry.register(_FileReader(plugin))
    _save(storage, uri, "retrieval_test", "note", {"local_payload": "A note"})
    bad = {"local_payload": "Wrong"}
    retracted = _save(storage, uri, "bad_translator", "live_doc", bad)
    storage.update_weight(retracted, 0, tombstone=True)
    for text in ("La page", "Die Seite"):
        _save(storage, uri, "translator", "live_doc", {"local_payload": text})
    _save(storage, uri, "retrieval_test", "live_doc", {})

    # When the address is read, then the file comes first and nothing is missing
    answers = await _read_all(tenants, registry, uri)
    assert answers == ["The page", "A note", "La page", "Die Seite"]


@pytest.mark.asyncio
async def test_a_plugin_that_keeps_the_text_needs_no_source(tenants, storage):
    # Given a page that is gone, and a plugin that kept its text and a record of it
    uri = "file:///gone.md"
    kept = {"local_payload": "Kept"}
    text = _save(storage, uri, "retrieval_test", "live_doc", kept)
    _save(storage, uri, "retrieval_test", "live_doc", {"n": 1})

    # When it is read, then both come back, with no word of the page
    answers = await _read_all(tenants, _registry_with_reader(), uri)
    assert answers == ["Kept", {"n": 1}]

    # When the text is retracted, then the plugin's other record still comes back
    storage.update_weight(text, 0, tombstone=True)
    assert await _read_all(tenants, _registry_with_reader(), uri) == [{"n": 1}]


@pytest.mark.asyncio
async def test_a_record_that_borrows_the_reserved_key_is_still_read(tenants, storage):
    # Given a record with something that isn't text where a sent-in text would be
    _save(storage, "note://1", "retrieval_test", "note", {"n": 1, "_sent_text": 5})

    # When it is read, then the rest of the record comes back
    answers = await _read_all(tenants, _registry_with_reader(), "note://1")
    assert answers == [{"n": 1}]


@pytest.mark.asyncio
async def test_a_retracted_record_comes_back_only_by_itself(tenants, storage):
    # Given a text that was sent in and retracted since
    registry = _registry_with_reader()
    sent = _save(storage, "topic://x", "retrieval_test", "live_doc", {})
    storage.keep_sent_text("topic://x", "retrieval_test", "Sent")
    storage.update_weight(sent, 0, tombstone=True)

    # When it is read, then it still comes back
    assert await _read_all(tenants, registry, "topic://x") == ["Sent"]

    # When another document has a segment at that address
    text = {"local_payload": "Whole"}
    other = storage.save_parent("note://1", "retrieval_test", "live_doc", text)
    _save(storage, "topic://x", "retrieval_test", "live_doc", {}, parent_id=other)

    # Then only that document comes back
    assert await _read_all(tenants, registry, "topic://x") == ["Whole"]


@pytest.mark.asyncio
async def test_all_segments_that_share_an_address_are_read(tenants, storage, tmp_path):
    # Given a page with a part that one plugin explained twice, and another plugin
    # only pointed to
    page = tmp_path / "page.md"
    page.write_text("The page")
    uri = page.as_uri()
    registry = _registry_with_reader()
    registry.register(_FileReader("explainer"))
    for plugin, segments in (
        ("retrieval_test", [{}]),
        ("explainer", [{"local_payload": "First"}, {"local_payload": "Second"}]),
    ):
        parent = storage.save_parent(uri, plugin, "live_doc", {})
        for metadata in segments:
            _save(storage, f"{uri}#0", plugin, "live_doc", metadata, parent_id=parent)

    # When the part is read, then both explanations come back, and the page
    answers = await _read_all(tenants, registry, f"{uri}#0")
    assert answers == ["First", "Second", "The page"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["get_full_document", "get_document_segments"])
async def test_each_tenant_reads_its_own_document(tenants, tool):
    # Given two tenants with a note under the same URI
    for tenant_id in ("default", "acme"):
        tenants.create_tenant(tenant_id)
        tenants.get_adapter(tenant_id).save_payload(
            uri="note://1",
            metadata={"local_payload": tenant_id, "owner": tenant_id},
            vector=[0.1] * 768,
            plugin="retrieval_test",
            record_type="note",
        )
    retrieval = DocumentRetrievalPlugin(tenants, _registry_with_reader())

    # When the note is read for a tenant, or for none
    [default] = await retrieval.call_tool(tool, {"uri": "note://1"})
    [acme] = await retrieval.call_tool(tool, {"uri": "note://1", "tenant_id": "acme"})

    # Then the answer is that tenant's own, and the default one's for none
    assert ("default" in default.text, "acme" in default.text) == (True, False)
    assert ("default" in acme.text, "acme" in acme.text) == (False, True)
    with pytest.raises(ValueError, match="'globex' is not registered"):
        await retrieval.call_tool(tool, {"uri": "note://1", "tenant_id": "globex"})
