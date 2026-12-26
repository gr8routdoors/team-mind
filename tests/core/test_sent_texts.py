"""A text that was sent in is kept with the record that was made from it."""

import asyncio

import pytest

from team_mind_mcp.ingestion import IngestionEvent, IngestionPipeline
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


@pytest.mark.asyncio
async def test_a_text_outlives_the_record_that_the_plugin_replaced(
    storage, plugin, ingest
):
    # Given a plugin that adds its new record before it removes the old one
    plugin.adds_before_it_removes = True
    await ingest(NOTE, "Stored")

    # When a newer text is sent in
    await ingest(NOTE, "Newer")

    # Then the newer text is kept with the new record
    assert _made_from_and_kept(storage, NOTE) == [("Newer", "Newer")]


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
    assert storage.read_sent_text(NOTE) is None
