"""A text that was sent in is kept with the record that was made from it."""

import asyncio
import sqlite3

import pytest

from team_mind_mcp.ingestion import (
    IngestionBundle,
    IngestionEvent,
    IngestionPipeline,
)
from team_mind_mcp.server import IngestProcessor, PluginRegistry
from team_mind_mcp.storage import StorageAdapter

NOTE = "note://1"


class _Plugin(IngestProcessor):
    """Works on a source for a while and then stores what it made of it."""

    name = "notes"

    def __init__(self) -> None:
        self.seconds_to_work = {}
        self.adds_before_it_removes = False
        self.stores_a_draft_first = False
        self.first_try_fails = False
        self.marks_its_progress = None
        self.problem = None

    async def process_bundle(self, bundle) -> list[IngestionEvent]:
        for uri in bundle.uris:
            if self.marks_its_progress:
                mark = bundle.storage.save_payload(
                    uri, {}, [0.0] * 768, self.name, "progress"
                )
            text = bundle.contents.get(uri, "the file")
            if self.stores_a_draft_first:
                self._store(bundle.storage, uri, {"made_from": text})
            await asyncio.sleep(self.seconds_to_work.get(text, 0))
            if self.first_try_fails:
                self._store_and_undo(bundle.storage, uri, {"made_from": text})
            if self.problem == "undone":
                bundle.failures[uri] = self.problem
                return []
            self._store(bundle.storage, uri, {"made_from": text})
            if self.marks_its_progress:
                bundle.storage.update_metadata(mark, {"done": True})
                self._delete_mark(bundle.storage, uri, mark)
            if self.problem == "raises":
                raise RuntimeError("broken")
            if self.problem:
                bundle.failures[uri] = self.problem
        return [IngestionEvent(self.name, "note", bundle.uris, [])]

    def _delete_mark(self, storage, uri, mark) -> None:
        if self.marks_its_progress == "by id":
            storage.delete_by_id(mark)
        else:
            storage.delete_by_uri(uri, self.name, "progress")

    def _store_and_undo(self, storage, uri, metadata) -> None:
        with pytest.raises(RuntimeError), storage.transaction():
            self._store(storage, uri, metadata)
            raise RuntimeError("broken")

    def _store(self, storage, uri, metadata) -> None:
        stored = storage.lookup_existing_docs(uri, self.name, "note")
        if stored and not self.adds_before_it_removes:
            storage.update_metadata(stored[0]["id"], metadata)
            return
        storage.save_payload(uri, metadata, [0.0] * 768, self.name, "note")
        for old in stored:
            storage.delete_by_id(old["id"])


@pytest.fixture
def storage(tmp_path):
    adapter = StorageAdapter(str(tmp_path / "db.sqlite"))
    adapter.initialize()
    yield adapter
    adapter.close()


@pytest.fixture
def plugin():
    return _Plugin()


@pytest.fixture
def ingest(storage, plugin):
    """Ingest an address, with a text that is sent in for it or from its source."""
    registry = PluginRegistry()
    registry.register(plugin, semantic_types=["*"])
    pipeline = IngestionPipeline(registry, storage=storage)

    async def run(uri: str, text: str | None = None) -> None:
        sent = {} if text is None else {uri: text}
        types = {uri: "text/plain"}
        await pipeline.ingest([uri], contents=sent, declared_media_types=types)

    return run


def _made_from_and_kept(storage, uri: str) -> list[tuple]:
    records = storage.lookup_existing_docs(uri, "notes", "note")
    metadata = [
        storage.get_document_with_segments(record["id"])["parent"]["metadata"]
        for record in records
    ]
    return [(each["made_from"], each.get("_sent_text")) for each in metadata]


@pytest.mark.parametrize("earlier", [None, "Stored"], ids=["new", "stored"])
@pytest.mark.parametrize(("first", "second"), [(0.02, 0.06), (0.06, 0.02)])
@pytest.mark.asyncio
async def test_overlapping_texts_stay_with_their_record(
    storage, plugin, ingest, earlier, first, second
):
    # Given a plugin that takes longer for one text than for the other
    if earlier:
        await ingest(NOTE, earlier)
    plugin.seconds_to_work = {"First": first, "Second": second}

    # When both are sent in for one address at the same time
    await asyncio.gather(ingest(NOTE, "First"), ingest(NOTE, "Second"))

    # Then the text that is kept is the one that the record was made from
    last = "Second" if second > first else "First"
    assert _made_from_and_kept(storage, NOTE) == [(last, last)]


@pytest.mark.asyncio
async def test_a_file_that_is_stored_last_leaves_no_text(
    storage, plugin, ingest, tmp_path
):
    # Given a file that takes longer than a text that is sent in for it
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()
    plugin.seconds_to_work = {"the file": 0.05}

    # When both are ingested at the same time
    await asyncio.gather(ingest(uri), ingest(uri, "Sent"))

    # Then the record is of the file, without the text
    assert _made_from_and_kept(storage, uri) == [("the file", None)]


@pytest.mark.parametrize("problem", ["raises", "a later step failed"])
@pytest.mark.asyncio
async def test_a_failure_after_storing_keeps_the_new_text(
    storage, plugin, ingest, problem
):
    # Given a stored text
    await ingest(NOTE, "Stored")

    # When the plugin fails after it stored a newer one
    plugin.problem = problem
    await ingest(NOTE, "Newer")

    # Then the newer text is kept
    assert _made_from_and_kept(storage, NOTE) == [("Newer", "Newer")]


@pytest.mark.parametrize("text", ["Stored", "Newer"], ids=["same", "newer"])
@pytest.mark.asyncio
async def test_a_text_outlives_the_record_that_the_plugin_replaced(
    storage, plugin, ingest, text
):
    # Given a plugin that adds its new record before it removes the old one
    plugin.adds_before_it_removes = True
    await ingest(NOTE, "Stored")

    # When a text is sent in again
    await ingest(NOTE, text)

    # Then it is kept with the new record
    assert _made_from_and_kept(storage, NOTE) == [(text, text)]


@pytest.mark.parametrize("deleted", ["by id", "by uri"])
@pytest.mark.asyncio
async def test_a_text_outlives_a_record_of_the_plugins_progress(
    storage, plugin, ingest, deleted
):
    # Given a plugin that stores its progress next to its record for a while
    plugin.marks_its_progress = deleted

    # When a text is sent in
    await ingest(NOTE, "First")

    # Then the text is kept with the record that is left
    assert _made_from_and_kept(storage, NOTE) == [("First", "First")]


@pytest.mark.asyncio
async def test_a_batch_of_texts_does_not_bring_back_a_replaced_one(
    storage, plugin, tmp_path
):
    # Given a batch of texts, where the plugin takes long over the second
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()
    registry = PluginRegistry()
    registry.register(plugin, semantic_types=["*"])
    pipeline = IngestionPipeline(registry, storage=storage)
    plugin.seconds_to_work = {"Second": 0.1}
    texts = {uri: "First", NOTE: "Second"}
    types = dict.fromkeys(texts, "text/plain")
    batch = asyncio.create_task(
        pipeline.ingest(list(texts), contents=texts, declared_media_types=types)
    )
    while not storage.lookup_existing_docs(uri, "notes", "note"):
        await asyncio.sleep(0)

    # When the first address is ingested from its file meanwhile
    await pipeline.ingest([uri])
    assert not batch.done()
    await batch

    # Then the end of the batch leaves the file's record as it is
    assert _made_from_and_kept(storage, uri) == [("the file", None)]


@pytest.mark.parametrize("first_source", ["First", None], ids=["text", "file"])
@pytest.mark.asyncio
async def test_a_record_that_is_stored_twice_has_its_own_text(
    storage, plugin, ingest, tmp_path, first_source
):
    # Given a plugin that stores a draft, works on it, and stores the result
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()
    plugin.stores_a_draft_first = True
    plugin.seconds_to_work = {"First": 0.05, "the file": 0.05}

    # When another text is sent in between the draft and the result
    first = asyncio.create_task(ingest(uri, first_source))
    while not storage.lookup_existing_docs(uri, "notes", "note"):
        await asyncio.sleep(0)
    await ingest(uri, "Second")
    await first

    # Then the text of the draft's own ingest is kept, or none for a file
    made_from = first_source or "the file"
    assert _made_from_and_kept(storage, uri) == [(made_from, first_source)]


@pytest.mark.asyncio
async def test_a_second_try_keeps_the_new_text(storage, plugin, ingest):
    # Given a stored text
    await ingest(NOTE, "Stored")

    # When the plugin's first try to store a newer one is undone
    plugin.first_try_fails = True
    await ingest(NOTE, "Newer")

    # Then the second try keeps the newer text
    assert _made_from_and_kept(storage, NOTE) == [("Newer", "Newer")]


@pytest.mark.asyncio
async def test_a_text_whose_record_is_undone_is_not_kept(
    storage, plugin, ingest, tmp_path
):
    # Given a stored file
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()
    await ingest(uri)

    # When a text is sent in for it, and the plugin undoes what it stored
    plugin.first_try_fails = True
    plugin.problem = "undone"
    await ingest(uri, "Newer")

    # Then the file's record doesn't get the text
    assert _made_from_and_kept(storage, uri) == [("the file", None)]


@pytest.mark.parametrize("sent", [True, False], ids=["sent in", "from files"])
@pytest.mark.asyncio
async def test_a_text_sent_in_during_a_batch_stays(storage, plugin, sent, tmp_path):
    # Given a batch of two sources, where the plugin takes long over the second
    uris = []
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text("the file")
        uris.append((tmp_path / name).as_uri())
    registry = PluginRegistry()
    registry.register(plugin, semantic_types=["*"])
    pipeline = IngestionPipeline(registry, storage=storage)
    texts = {uris[0]: "First", uris[1]: "Other"} if sent else {}
    batch = asyncio.create_task(pipeline.ingest(uris, contents=texts))
    while not storage.lookup_existing_docs(uris[0], "notes", "note"):
        plugin.seconds_to_work = {"Other": 0.1, "the file": 0.1}
        await asyncio.sleep(0)

    # When a newer text is sent in for the first
    await pipeline.ingest([uris[0]], contents={uris[0]: "Newer"})
    assert not batch.done()
    await batch

    # Then the end of the batch leaves it in place
    assert _made_from_and_kept(storage, uris[0]) == [("Newer", "Newer")]


@pytest.mark.parametrize("problem", ["raises", "a later step failed"])
@pytest.mark.asyncio
async def test_a_failure_leaves_no_old_text_on_the_record_of_a_file(
    storage, plugin, ingest, tmp_path, problem
):
    # Given a text that was sent in for a file
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()
    plugin.adds_before_it_removes = True
    await ingest(uri, "Stored")

    # When the plugin fails after it replaced the record with one of the file
    plugin.problem = problem
    await ingest(uri)

    # Then the new record doesn't get the old text
    assert _made_from_and_kept(storage, uri) == [("the file", None)]


@pytest.mark.asyncio
async def test_a_text_is_deleted_with_its_record(storage, ingest):
    # Given a text, and another record of the same plugin
    await ingest(NOTE, "Stored")
    storage.save_payload(NOTE, {}, [0.0] * 768, "notes", "fact")

    # When the text's record is deleted, and nothing is being ingested
    storage.delete_by_uri(NOTE, "notes", "note")

    # Then the text is gone too
    assert storage.read_sent_texts(NOTE) == {}


class _Storing(IngestProcessor):
    """Stores each source in the way that a test gives it."""

    name = ""

    def __init__(self, name: str, store) -> None:
        self.name = name
        self._store_one = store

    async def process_bundle(self, bundle) -> list[IngestionEvent]:
        for uri in bundle.uris:
            text = bundle.contents.get(uri, "the file")
            await self._store_one(bundle.storage, uri, text)
        return [IngestionEvent(self.name, "note", bundle.uris, [])]


def _save(storage, uri, plugin, metadata) -> int:
    return storage.save_payload(uri, metadata, [0.0] * 768, plugin, "note")


async def _ingest_with(storage, uri, text, *plugins) -> IngestionBundle:
    registry = PluginRegistry()
    for plugin in plugins:
        registry.register(plugin, semantic_types=["*"])
    pipeline = IngestionPipeline(registry, storage=storage)
    sent = {} if text is None else {uri: text}
    types = {uri: "text/plain"}
    return await pipeline.ingest([uri], contents=sent, declared_media_types=types)


@pytest.mark.parametrize("deleted", ["by id", "by uri"])
@pytest.mark.parametrize("text", ["Sent", None], ids=["sent", "file"])
@pytest.mark.asyncio
async def test_a_text_outlives_a_copy_that_the_plugin_kept_for_a_while(
    storage, tmp_path, deleted, text
):
    # Given a plugin that keeps the raw text until it has stored its record
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()

    async def store(storage, uri, text) -> None:
        payload = {"local_payload": text}
        raw = storage.save_payload(uri, payload, [0.0] * 768, "notes", "raw")
        _save(storage, uri, "notes", {"made_from": text})
        if deleted == "by id":
            storage.delete_by_id(raw)
        else:
            storage.delete_by_uri(uri, "notes", "raw")

    # When a source is ingested
    await _ingest_with(storage, uri, text, _Storing("notes", store))

    # Then the text is kept with the record, if it was sent in
    assert _made_from_and_kept(storage, uri) == [(text or "the file", text)]


@pytest.mark.asyncio
async def test_a_text_moves_to_the_record_of_another_plugin(storage):
    # Given one plugin that gives up, and one that stores its record meanwhile
    is_stored = asyncio.Event()

    async def give_up(storage, uri, text) -> None:
        draft = _save(storage, uri, "drafts", {})
        await is_stored.wait()
        storage.delete_by_id(draft)

    async def store(storage, uri, text) -> None:
        _save(storage, uri, "notes", {"made_from": text})
        is_stored.set()

    # When a text is sent in for both
    plugins = [_Storing("drafts", give_up), _Storing("notes", store)]
    await _ingest_with(storage, NOTE, "Sent", *plugins)

    # Then it is kept with the record that there is
    assert _made_from_and_kept(storage, NOTE) == [("Sent", "Sent")]


@pytest.mark.parametrize("key", ["part", "local_payload"])
@pytest.mark.asyncio
async def test_a_text_moves_off_a_record_that_becomes_a_segment(storage, key):
    # Given a plugin that stores the parts before the record that they belong to
    async def store(storage, uri, text) -> None:
        parts = [{key: word} for word in text.split()]
        ids = [_save(storage, uri, "notes", part) for part in parts]
        parent = _save(storage, uri, "notes", {"made_from": text})
        for doc_id, part in zip(ids, parts, strict=True):
            storage.update_metadata(doc_id, part, parent_id=parent)

    # When a text is sent in
    await _ingest_with(storage, NOTE, "One two", _Storing("notes", store))

    # Then the record holds the text, and the parts don't
    [root] = storage.find_root_documents(NOTE)
    document = storage.get_document_with_segments(root)
    assert document["parent"]["metadata"]["_sent_text"] == "One two"
    segments = [segment["metadata"] for segment in document["segments"]]
    assert segments == [{key: "One"}, {key: "two"}]


@pytest.mark.asyncio
async def test_a_text_that_arrives_meanwhile_outlives_a_helper_record(
    storage, tmp_path
):
    # Given a plugin that marks its progress while it reads a file, and then skips it
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()
    is_working = asyncio.Event()

    async def store(storage, uri, text) -> None:
        if text == "Sent":
            _save(storage, uri, "notes", {"made_from": text})
            return
        mark = storage.save_payload(uri, {}, [0.0] * 768, "notes", "progress")
        is_working.set()
        await asyncio.sleep(0.05)
        storage.delete_by_id(mark)
        raise RuntimeError("nothing to do")

    # When a text is sent in for the file meanwhile
    plugin = _Storing("notes", store)
    reading = asyncio.create_task(_ingest_with(storage, uri, None, plugin))
    await is_working.wait()
    await _ingest_with(storage, uri, "Sent", plugin)
    await reading

    # Then the text is kept with its record
    assert _made_from_and_kept(storage, uri) == [("Sent", "Sent")]


@pytest.mark.asyncio
async def test_a_plugin_that_stores_nothing_leaves_other_records_alone(storage):
    # Given a record of one plugin, and one with a text of its own by another
    _save(storage, NOTE, "notes", {"made_from": "elsewhere"})
    old = _save(storage, NOTE, "copies", {"local_payload": "Old"})

    async def give_up(storage, uri, text) -> None:
        storage.delete_by_id(old)
        raise RuntimeError("broken")

    # When a text is sent in, and the plugin fails after it deleted its record
    await _ingest_with(storage, NOTE, "Sent", _Storing("copies", give_up))

    # Then the other record doesn't get the text
    assert _made_from_and_kept(storage, NOTE) == [("elsewhere", None)]


@pytest.mark.parametrize("way", ["updates", "replaces", "adds a parent"])
@pytest.mark.asyncio
async def test_a_plugin_with_a_payload_leaves_the_text_to_another(storage, way):
    # Given a plugin that starts with a draft and ends with a text of its own
    is_stored = asyncio.Event()
    own = {"local_payload": "Summary"}

    async def summarize(storage, uri, text) -> None:
        draft = _save(storage, uri, "summaries", {})
        await is_stored.wait()
        if way == "updates":
            storage.update_metadata(draft, own)
            return
        record = _save(storage, uri, "summaries", own)
        if way == "replaces":
            storage.delete_by_id(draft)
        else:
            storage.update_metadata(draft, {}, parent_id=record)

    async def store(storage, uri, text) -> None:
        _save(storage, uri, "notes", {"made_from": text})
        is_stored.set()

    # When a text is sent in for it and for a plugin that keeps none
    plugins = [_Storing("summaries", summarize), _Storing("notes", store)]
    await _ingest_with(storage, NOTE, "Sent", *plugins)

    # Then the text is kept with the record of the other plugin
    assert _made_from_and_kept(storage, NOTE) == [("Sent", "Sent")]


@pytest.mark.asyncio
async def test_a_text_that_one_plugin_skips_is_kept(storage):
    # Given a plugin that has a text of its own, and one that skips what it knows
    async def summarize(storage, uri, text) -> None:
        known = storage.lookup_existing_docs(uri, "summaries", "note")
        own = {"local_payload": f"Summary of {text!r}"}
        if known:
            storage.update_metadata(known[0]["id"], own)
        else:
            _save(storage, uri, "summaries", own)

    async def store(storage, uri, text) -> None:
        await asyncio.sleep(0.01)  # Until the other plugin is done
        if not storage.lookup_existing_docs(uri, "notes", "note"):
            _save(storage, uri, "notes", {"made_from": text.strip()})

    plugins = [_Storing("summaries", summarize), _Storing("notes", store)]
    await _ingest_with(storage, NOTE, "Sent", *plugins)

    # When a text is sent in that only the first plugin stores
    await _ingest_with(storage, NOTE, "Sent\n", *reversed(plugins))

    # Then it is the one that is kept
    assert _made_from_and_kept(storage, NOTE) == [("Sent", "Sent\n")]


@pytest.mark.parametrize("fails", [False, True], ids=["done", "fails"])
@pytest.mark.asyncio
async def test_a_file_takes_no_text_from_a_record_that_becomes_a_segment(
    storage, tmp_path, fails
):
    # Given a text that was sent in for a file
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()

    async def store(storage, uri, text) -> None:
        stored = storage.lookup_existing_docs(uri, "notes", "note")
        record = _save(storage, uri, "notes", {"made_from": text})
        for old in stored:
            storage.update_metadata(old["id"], {"made_from": "old"}, parent_id=record)
        if stored and fails:
            raise RuntimeError("broken")

    plugin = _Storing("notes", store)
    await _ingest_with(storage, uri, "Sent", plugin)

    # When the plugin makes its record a part of a new one of the file
    await _ingest_with(storage, uri, None, plugin)

    # Then neither has the text
    [root] = storage.find_root_documents(uri)
    document = storage.get_document_with_segments(root)
    assert document["parent"]["metadata"] == {"made_from": "the file"}
    assert document["segments"][0]["metadata"] == {"made_from": "old"}


@pytest.mark.parametrize("way", ["by id", "by uri", "payload"])
@pytest.mark.asyncio
async def test_each_plugin_has_its_own_copy_of_the_text(storage, way):
    # Given a text that two plugins stored
    async def store(storage, uri, text) -> None:
        _save(storage, uri, "notes", {"made_from": text})

    async def store_too(storage, uri, text) -> None:
        _save(storage, uri, "others", {})

    plugins = [_Storing("others", store_too), _Storing("notes", store)]
    await _ingest_with(storage, NOTE, "Sent", *plugins)

    # When the record of one is deleted or gets a text of its own
    [record] = storage.lookup_existing_docs(NOTE, "others", "note")
    if way == "by id":
        storage.delete_by_id(record["id"])
    elif way == "by uri":
        storage.delete_by_uri(NOTE, "others", "note")
    else:
        storage.update_metadata(record["id"], {"local_payload": "Own"})

    # Then the other still has the text
    assert _made_from_and_kept(storage, NOTE) == [("Sent", "Sent")]


@pytest.mark.asyncio
async def test_a_file_ingest_leaves_a_text_that_another_plugin_stored_meanwhile(
    storage, tmp_path
):
    # Given one plugin that ends up with the file, and one that does with the text
    uri = (tmp_path / "a.txt").as_uri()
    (tmp_path / "a.txt").write_text("the file")

    def working(name: str, seconds: dict[str, float]) -> _Storing:
        async def store(storage, uri, text) -> None:
            await asyncio.sleep(seconds[text])
            storage.delete_by_uri(uri, name, "note")
            _save(storage, uri, name, {"made_from": text})

        return _Storing(name, store)

    first = working("first", {"Sent": 0, "the file": 0.1})
    second = working("second", {"Sent": 0.05, "the file": 0})

    # When both are ingested at once
    await asyncio.gather(
        _ingest_with(storage, uri, None, first, second),
        _ingest_with(storage, uri, "Sent", first, second),
    )

    # Then only the second still has its copy
    assert storage.read_sent_texts(uri) == {"second": "Sent"}


@pytest.mark.asyncio
async def test_an_old_text_goes_if_a_second_store_of_a_file_is_undone(
    storage, tmp_path
):
    # Given a text that was sent in for a file
    (tmp_path / "a.txt").write_text("the file")
    uri = (tmp_path / "a.txt").as_uri()

    async def store(storage, uri, text) -> None:
        stored = storage.lookup_existing_docs(uri, "notes", "note")
        if not stored:
            _save(storage, uri, "notes", {"made_from": text})
            return
        storage.update_metadata(stored[0]["id"], {"made_from": text})
        with pytest.raises(RuntimeError), storage.transaction():
            storage.delete_by_id(stored[0]["id"])
            _save(storage, uri, "notes", {"made_from": text})
            raise RuntimeError("broken")

    plugin = _Storing("notes", store)
    await _ingest_with(storage, uri, "Sent", plugin)

    # When the plugin reads the file, and undoes a part of what it stored
    await _ingest_with(storage, uri, None, plugin)

    # Then the text is gone
    assert _made_from_and_kept(storage, uri) == [("the file", None)]


def test_a_text_moves_off_a_new_segment_outside_an_ingest(storage):
    # Given a record that holds a text, and one without
    first = _save(storage, NOTE, "notes", {"made_from": "Sent"})
    storage.keep_sent_text(NOTE, "notes", "Sent")
    second = _save(storage, NOTE, "notes", {"made_from": "Sent"})

    # When the first becomes a segment of the second, and nothing is being ingested
    storage.update_metadata(first, {}, parent_id=second)

    # Then the second holds the text
    document = storage.get_document_with_segments(second)
    assert document["parent"]["metadata"]["_sent_text"] == "Sent"
    assert document["segments"][0]["metadata"] == {}


@pytest.mark.parametrize("text", ["Sent", None], ids=["sent", "file"])
@pytest.mark.asyncio
async def test_a_plugin_with_nothing_new_waits_for_no_other_program(
    storage, tmp_path, text
):
    # Given a stored text or file, and another program that is writing
    uri = (tmp_path / "a.txt").as_uri()
    (tmp_path / "a.txt").write_text("the file")
    other = sqlite3.connect(tmp_path / "db.sqlite")

    async def store(storage, uri, text) -> None:
        if storage.lookup_existing_docs(uri, "notes", "note"):
            other.execute("BEGIN IMMEDIATE")
        else:
            _save(storage, uri, "notes", {"made_from": text})

    plugin = _Storing("notes", store)
    await _ingest_with(storage, uri, text, plugin)
    storage._conn.execute("PRAGMA busy_timeout = 0")

    # When the same is ingested again
    # Then there is nothing to change, so nothing to wait for
    result = await _ingest_with(storage, uri, text, plugin)
    assert other.in_transaction
    assert not result.plugin_errors
    other.close()
