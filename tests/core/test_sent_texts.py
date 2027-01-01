"""A text that was sent in is kept with the record that was made from it."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

import pytest
from ingesting import another_program_writing, ingest
from stand_ins import StandInProcessor
from stored import read_records, save_record

from team_mind_mcp.ingestion import IngestionBundle, IngestionEvent, IngestionPipeline
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.storage import SENT_TEXT, StorageAdapter

NOTE = "note://1"

# What a record is made from if no text was sent in.
THE_FILE = "the file"

# Stores the source with a URI, given its text or ``THE_FILE``.
Store = Callable[[str, str], Awaitable[None]]

# Writes the note with a URI, given the text that it is made from.
Write = Callable[[StorageAdapter, str, str], None]


class StepFailedError(Exception):
    """A plugin reports that it couldn't finish a source, and goes on."""


class UndoneError(Exception):
    """Undoes the transaction that it is raised in."""


class StoringPlugin(StandInProcessor):
    """Stores each source in the way that a test gives it."""

    def __init__(self, store: Store, name: str) -> None:
        super().__init__(name)
        self._store = store

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        for uri in bundle.uris:
            try:
                await self._store(uri, bundle.contents.get(uri, THE_FILE))
            except StepFailedError as error:
                bundle.failures[uri] = str(error)
        return await super().process_bundle(bundle)


def register(registry: PluginRegistry, store: Store, name: str = "notes") -> None:
    registry.register(StoringPlugin(store, name), semantic_types=["*"])


@pytest.fixture
def file_uri(page: Path) -> str:
    """The URI of a file. A text can be sent in for it too."""
    return page.as_uri()


def save(storage: StorageAdapter, uri: str, text: str) -> int:
    """Save a note that is made from a text."""
    return save_record(storage, uri, {"made_from": text})


def save_sent(storage: StorageAdapter, uri: str, text: str) -> int:
    """Save a note as it is after its text was sent in."""
    note = save(storage, uri, text)
    storage.keep_sent_text(uri, "notes", text)
    return note


def update(storage: StorageAdapter, uri: str, text: str) -> None:
    """Make the note with this URI from a text, whether it is there yet or not."""
    stored = storage.lookup_existing_docs(uri, "notes", "note")
    if stored:
        storage.update_metadata(stored[0]["id"], {"made_from": text})
    else:
        save(storage, uri, text)


def add_and_remove(storage: StorageAdapter, uri: str, text: str) -> None:
    """Make a new note from a text, and only then remove the old one."""
    stored = storage.lookup_existing_docs(uri, "notes", "note")
    save(storage, uri, text)
    for old in stored:
        storage.delete_by_id(old["id"])


def remove_and_add(storage: StorageAdapter, uri: str, text: str) -> None:
    """Remove the old note, and make a new one from a text."""
    storage.delete_by_uri(uri, "notes", "note")
    save(storage, uri, text)


def read_notes(storage: StorageAdapter, uri: str) -> list[tuple[str, str | None]]:
    """What each note was made from, and the text that is kept with it."""
    return [
        (record.metadata["made_from"], record.metadata.get(SENT_TEXT))
        for record in read_records(storage, "note")
        if (record.uri, record.plugin) == (uri, "notes")
    ]


# --- One ingest at a time ---


@pytest.mark.parametrize("text", ["Stored", "Newer"], ids=["same", "newer"])
@pytest.mark.parametrize("replace", [add_and_remove, remove_and_add])
@pytest.mark.asyncio
async def test_a_text_is_kept_with_the_record_that_replaces_another(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    replace: Write,
    text: str,
) -> None:
    # Given a stored text, and a plugin that stores a new record each time
    save_sent(storage, NOTE, "Stored")

    async def store(uri: str, text: str) -> None:
        replace(storage, uri, text)

    register(registry, store)

    # When a text is sent in again
    await ingest(pipeline, sent={NOTE: text})

    # Then it is kept with the new record
    assert read_notes(storage, NOTE) == [(text, text)]


@pytest.mark.parametrize("failure", [RuntimeError, StepFailedError])
@pytest.mark.asyncio
async def test_a_failure_after_storing_keeps_the_new_text(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    failure: type[Exception],
) -> None:
    # Given a stored text, and a plugin that stores the next one and then fails
    save_sent(storage, NOTE, "Stored")

    async def store(uri: str, text: str) -> None:
        update(storage, uri, text)
        raise failure("broken")

    register(registry, store)

    # When a newer text is sent in, then it is kept
    await ingest(pipeline, sent={NOTE: "Newer"})
    assert read_notes(storage, NOTE) == [("Newer", "Newer")]


@pytest.mark.parametrize("failure", [RuntimeError, StepFailedError])
@pytest.mark.asyncio
async def test_a_failure_leaves_no_old_text_on_the_record_of_a_file(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    failure: type[Exception],
) -> None:
    # Given a text that was sent in for a file, and a plugin that fails after it
    # replaced the record
    save_sent(storage, file_uri, "Stored")

    async def store(uri: str, text: str) -> None:
        add_and_remove(storage, uri, text)
        raise failure("broken")

    register(registry, store)

    # When the file is ingested, then its record doesn't get the old text
    await ingest(pipeline, file_uri)
    assert read_notes(storage, file_uri) == [(THE_FILE, None)]


def try_in_vain(write: Write, storage: StorageAdapter, uri: str, text: str) -> None:
    """Write a note in a transaction that is undone."""
    with suppress(UndoneError), storage.transaction():
        write(storage, uri, text)
        raise UndoneError


@pytest.mark.asyncio
async def test_a_second_try_keeps_the_new_text(
    storage: StorageAdapter, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a stored text, and a plugin that needs two tries to store the next one
    save_sent(storage, NOTE, "Stored")

    async def store(uri: str, text: str) -> None:
        try_in_vain(update, storage, uri, text)
        update(storage, uri, text)

    register(registry, store)

    # When a newer text is sent in, then it is kept
    await ingest(pipeline, sent={NOTE: "Newer"})
    assert read_notes(storage, NOTE) == [("Newer", "Newer")]


@pytest.mark.asyncio
async def test_a_text_whose_record_is_undone_is_not_kept(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given the record of a file, and a plugin that undoes what it stores
    save(storage, file_uri, THE_FILE)

    async def store(uri: str, text: str) -> None:
        try_in_vain(update, storage, uri, text)
        raise StepFailedError("undone")

    register(registry, store)

    # When a text is sent in for the file, then the file's record doesn't get it
    await ingest(pipeline, sent={file_uri: "Newer"})
    assert read_notes(storage, file_uri) == [(THE_FILE, None)]


@pytest.mark.asyncio
async def test_an_old_text_goes_if_a_second_store_of_a_file_is_undone(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given a text that was sent in for a file, and a plugin that stores the file,
    # tries to store it again, and undoes that
    save_sent(storage, file_uri, "Sent")

    async def store(uri: str, text: str) -> None:
        update(storage, uri, text)
        try_in_vain(remove_and_add, storage, uri, text)

    register(registry, store)

    # When the file is ingested, then the text is gone
    await ingest(pipeline, file_uri)
    assert read_notes(storage, file_uri) == [(THE_FILE, None)]


@pytest.mark.parametrize("text", ["Sent", None], ids=["text", "file"])
@pytest.mark.asyncio
async def test_a_plugin_with_nothing_new_waits_for_no_other_program(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    text: str | None,
) -> None:
    # Given a stored text or file, and a plugin that skips what it knows
    if text:
        save_sent(storage, file_uri, text)
    else:
        save(storage, file_uri, THE_FILE)

    async def skip(_uri: str, _text: str) -> None:
        pass

    register(registry, skip)

    # When the same is ingested again while another program is writing
    with another_program_writing(storage):
        bundle = await ingest(pipeline, sent={file_uri: text})

    # Then there is nothing to change, so nothing to wait for
    assert bundle.plugin_errors == {}


# --- Helper records ---


@pytest.mark.parametrize("deleted_by", ["id", "uri"])
@pytest.mark.asyncio
async def test_a_text_outlives_a_record_of_the_plugins_progress(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    deleted_by: str,
) -> None:
    # Given a plugin that stores its progress next to its record for a while
    async def store(uri: str, text: str) -> None:
        mark = save_record(storage, uri, record_type="progress")
        save(storage, uri, text)
        storage.update_metadata(mark, {"done": True})
        if deleted_by == "id":
            storage.delete_by_id(mark)
        else:
            storage.delete_by_uri(uri, "notes", "progress")

    register(registry, store)

    # When a text is sent in, then it is kept with the record that is left
    await ingest(pipeline, sent={NOTE: "First"})
    assert read_notes(storage, NOTE) == [("First", "First")]


@pytest.mark.parametrize("deleted_by", ["id", "uri"])
@pytest.mark.parametrize("sent", ["Sent", None], ids=["text", "file"])
@pytest.mark.asyncio
async def test_a_text_outlives_a_copy_that_the_plugin_kept_for_a_while(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    sent: str | None,
    deleted_by: str,
) -> None:
    # Given a plugin that keeps the raw text until it has stored its record
    async def store(uri: str, text: str) -> None:
        raw = save_record(storage, uri, {"local_payload": text}, record_type="raw")
        save(storage, uri, text)
        if deleted_by == "id":
            storage.delete_by_id(raw)
        else:
            storage.delete_by_uri(uri, "notes", "raw")

    register(registry, store)

    # When a source is ingested, then its text is kept if it was sent in
    await ingest(pipeline, sent={file_uri: sent})
    assert read_notes(storage, file_uri) == [(sent or THE_FILE, sent)]


@pytest.mark.asyncio
async def test_a_text_that_arrives_meanwhile_outlives_a_helper_record(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given a plugin that marks its progress while it reads a file, and then skips it
    is_reading, has_the_text = asyncio.Event(), asyncio.Event()

    async def store(uri: str, text: str) -> None:
        if text == "Sent":
            save(storage, uri, text)
            return
        mark = save_record(storage, uri, record_type="progress")
        is_reading.set()
        await has_the_text.wait()
        storage.delete_by_id(mark)
        raise RuntimeError("nothing to do")

    register(registry, store)

    # When a text is sent in for the file meanwhile
    reading = asyncio.create_task(ingest(pipeline, file_uri))
    await is_reading.wait()
    await ingest(pipeline, sent={file_uri: "Sent"})
    has_the_text.set()
    await reading

    # Then the text is kept with its record
    assert read_notes(storage, file_uri) == [("Sent", "Sent")]


@pytest.mark.parametrize("key", ["part", "local_payload"])
@pytest.mark.asyncio
async def test_a_text_moves_off_a_record_that_becomes_a_segment(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    key: str,
) -> None:
    # Given a plugin that stores the parts before the record that they belong to
    async def store(uri: str, text: str) -> None:
        parts = [{key: word} for word in text.split()]
        ids = [save_record(storage, uri, part) for part in parts]
        whole = save(storage, uri, text)
        for part_id, part in zip(ids, parts, strict=True):
            storage.update_metadata(part_id, part, parent_id=whole)

    register(registry, store)

    # When a text is sent in
    await ingest(pipeline, sent={NOTE: "One two"})

    # Then the whole record has the text, and the parts don't
    one, two, whole = read_records(storage)
    assert (one.metadata, two.metadata) == ({key: "One"}, {key: "two"})
    assert whole.metadata == {"made_from": "One two", SENT_TEXT: "One two"}
    assert one.parent_id == two.parent_id == whole.id


@pytest.mark.parametrize("fails", [False, True], ids=["done", "fails"])
@pytest.mark.asyncio
async def test_a_file_takes_no_text_from_a_record_that_becomes_a_segment(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    *,
    fails: bool,
) -> None:
    # Given a text that was sent in for a file, and a plugin that makes its record a
    # part of a new one
    old_id = save_sent(storage, file_uri, "Sent")

    async def store(uri: str, text: str) -> None:
        whole = save(storage, uri, text)
        storage.update_metadata(old_id, {"made_from": "old"}, parent_id=whole)
        if fails:
            raise RuntimeError("broken")

    register(registry, store)

    # When the file is ingested, then neither record has the text
    await ingest(pipeline, file_uri)
    old, whole = read_records(storage)
    assert old.parent_id == whole.id
    assert read_notes(storage, file_uri) == [("old", None), (THE_FILE, None)]


def test_a_text_moves_off_a_new_segment_outside_an_ingest(
    storage: StorageAdapter,
) -> None:
    # Given a record with a text, and one without
    first = save_sent(storage, NOTE, "Sent")
    second = save(storage, NOTE, "Sent")

    # When the first becomes a segment of the second, and nothing is being ingested
    storage.update_metadata(first, {"made_from": "a part"}, parent_id=second)

    # Then the second has the text
    assert read_notes(storage, NOTE) == [("a part", None), ("Sent", "Sent")]


def test_a_text_is_deleted_with_its_record(storage: StorageAdapter) -> None:
    # Given a text, and another record of the same plugin
    save_sent(storage, NOTE, "Stored")
    save_record(storage, NOTE, record_type="fact")

    # When the text's record is deleted, and nothing is being ingested
    storage.delete_by_uri(NOTE, "notes", "note")

    # Then the text is gone too
    assert storage.read_sent_texts(NOTE) == {}


# --- Several plugins ---


@pytest.mark.asyncio
async def test_a_text_moves_to_the_record_of_another_plugin(
    storage: StorageAdapter, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given one plugin that gives up, and one that stores its record meanwhile
    is_stored = asyncio.Event()

    async def give_up(uri: str, _text: str) -> None:
        draft = save_record(storage, uri, plugin="drafts")
        await is_stored.wait()
        storage.delete_by_id(draft)

    async def store(uri: str, text: str) -> None:
        save(storage, uri, text)
        is_stored.set()

    register(registry, give_up, "drafts")
    register(registry, store)

    # When a text is sent in for both, then it is kept with the record that there is
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert read_notes(storage, NOTE) == [("Sent", "Sent")]


@pytest.mark.asyncio
async def test_a_plugin_that_stores_nothing_leaves_other_records_alone(
    storage: StorageAdapter, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a record of one plugin, and a second plugin that fails after it deleted
    # its own, which had a text
    save(storage, NOTE, "elsewhere")
    old = save_record(storage, NOTE, {"local_payload": "Old"}, plugin="copies")

    async def give_up(_uri: str, _text: str) -> None:
        storage.delete_by_id(old)
        raise RuntimeError("broken")

    register(registry, give_up, "copies")

    # When a text is sent in, then the first plugin's record doesn't get it
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert read_notes(storage, NOTE) == [("elsewhere", None)]


@pytest.mark.parametrize("way", ["updates", "replaces", "adds a parent"])
@pytest.mark.asyncio
async def test_a_plugin_with_a_payload_leaves_the_text_to_another(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    way: str,
) -> None:
    # Given a plugin that starts with a draft and ends with a text of its own
    is_stored = asyncio.Event()
    own = {"local_payload": "Summary"}

    async def summarize(uri: str, _text: str) -> None:
        draft = save_record(storage, uri, plugin="summaries")
        await is_stored.wait()
        if way == "updates":
            storage.update_metadata(draft, own)
            return
        summary = save_record(storage, uri, own, plugin="summaries")
        if way == "replaces":
            storage.delete_by_id(draft)
        else:
            storage.update_metadata(draft, {}, parent_id=summary)

    # And one that keeps no text
    async def store(uri: str, text: str) -> None:
        save(storage, uri, text)
        is_stored.set()

    register(registry, summarize, "summaries")
    register(registry, store)

    # When a text is sent in for both, then it is kept with the second one's record
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert storage.read_sent_texts(NOTE) == {"notes": "Sent"}


@pytest.mark.asyncio
async def test_a_text_that_one_plugin_skips_is_kept(
    storage: StorageAdapter, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a stored text, and a summary of it by another plugin
    save_sent(storage, NOTE, "Sent")
    own = {"local_payload": "Summary"}
    summary = save_record(storage, NOTE, own, plugin="summaries")
    is_summarized = asyncio.Event()

    # And that only the summary is written again
    async def skip(_uri: str, _text: str) -> None:
        await is_summarized.wait()

    async def summarize(_uri: str, _text: str) -> None:
        storage.update_metadata(summary, own)
        is_summarized.set()

    register(registry, skip)
    register(registry, summarize, "summaries")

    # When the text is sent in with another end, then it is the one that is kept
    await ingest(pipeline, sent={NOTE: "Sent\n"})
    assert read_notes(storage, NOTE) == [("Sent", "Sent\n")]


@pytest.mark.asyncio
async def test_a_second_text_replaces_the_first_next_to_a_plugin_with_its_own(
    storage: StorageAdapter, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given two plugins that replace their record each time, of which the first also
    # keeps the text by itself
    async def copy(uri: str, text: str) -> None:
        await asyncio.sleep(0)  # The other plugin starts before this one stores.
        storage.delete_by_uri(uri, "copies", "note")
        save_record(storage, uri, {"local_payload": text}, plugin="copies")

    async def store(uri: str, text: str) -> None:
        await asyncio.sleep(0)
        remove_and_add(storage, uri, text)

    register(registry, copy, "copies")
    register(registry, store)

    # When two texts are sent in for one URI, one after the other
    for text in ("First.", "Second."):
        await ingest(pipeline, sent={NOTE: text})

    # Then the second one is kept
    assert storage.read_sent_texts(NOTE) == {"notes": "Second."}


@pytest.mark.parametrize("way", ["by id", "by uri", "payload"])
@pytest.mark.asyncio
async def test_each_plugin_has_its_own_copy_of_the_text(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    way: str,
) -> None:
    # Given a text that two plugins stored
    async def store(uri: str, text: str) -> None:
        save(storage, uri, text)

    async def store_too(uri: str, _text: str) -> None:
        save_record(storage, uri, plugin="others")

    register(registry, store_too, "others")
    register(registry, store)
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert storage.read_sent_texts(NOTE) == {"others": "Sent", "notes": "Sent"}

    # When the record of one is deleted or gets a text of its own
    [record] = storage.lookup_existing_docs(NOTE, "others", "note")
    if way == "by id":
        storage.delete_by_id(record["id"])
    elif way == "by uri":
        storage.delete_by_uri(NOTE, "others", "note")
    else:
        storage.update_metadata(record["id"], {"local_payload": "Own"})

    # Then the other still has the text
    assert storage.read_sent_texts(NOTE) == {"notes": "Sent"}


# --- Several ingests at a time ---


@pytest.mark.parametrize("earlier", [None, "Stored"], ids=["new", "stored"])
@pytest.mark.parametrize(
    ("seconds", "last"),
    [
        ({"First": 0.02, "Second": 0.06}, "Second"),
        ({"First": 0.06, "Second": 0.02}, "First"),
        ({"First": 0.06, THE_FILE: 0.02}, "First"),
        ({"First": 0.02, THE_FILE: 0.06}, THE_FILE),
    ],
    ids=["second text last", "first text last", "text last", "file last"],
)
@pytest.mark.asyncio
async def test_the_text_that_is_kept_is_the_one_that_was_stored_last(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    earlier: str | None,
    seconds: dict[str, float],
    last: str,
) -> None:
    # Given a plugin that takes longer for one source than for the other
    if earlier:
        save_sent(storage, file_uri, earlier)

    async def store(uri: str, text: str) -> None:
        await asyncio.sleep(seconds[text])
        update(storage, uri, text)

    register(registry, store)

    # When both are ingested for one URI at the same time
    await asyncio.gather(
        *(
            ingest(pipeline, sent={file_uri: None if text == THE_FILE else text})
            for text in seconds
        )
    )

    # Then the record has the text that it was made from, or none for the file
    kept = None if last == THE_FILE else last
    assert read_notes(storage, file_uri) == [(last, kept)]


@pytest.mark.parametrize("sent", ["First", None], ids=["text", "file"])
@pytest.mark.asyncio
async def test_a_record_that_is_stored_twice_has_its_own_text(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    sent: str | None,
) -> None:
    # Given a plugin that stores a draft, works on it, and stores the result
    has_a_draft, has_the_second = asyncio.Event(), asyncio.Event()

    async def store(uri: str, text: str) -> None:
        update(storage, uri, text)
        if text != "Second":
            has_a_draft.set()
            await has_the_second.wait()
        update(storage, uri, text)

    register(registry, store)

    # When another text is sent in between the draft and the result
    first = asyncio.create_task(ingest(pipeline, sent={file_uri: sent}))
    await has_a_draft.wait()
    await ingest(pipeline, sent={file_uri: "Second"})
    has_the_second.set()
    await first

    # Then the text of the draft's own ingest is kept, or none for a file
    assert read_notes(storage, file_uri) == [(sent or THE_FILE, sent)]


@pytest.mark.parametrize(
    ("in_the_batch", "meanwhile"),
    [("First", None), ("First", "Newer"), (None, "Newer")],
    ids=["text, then file", "text, then text", "file, then text"],
)
@pytest.mark.asyncio
async def test_the_end_of_a_batch_leaves_what_was_stored_meanwhile(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    in_the_batch: str | None,
    meanwhile: str | None,
) -> None:
    # Given a batch of two sources, where the plugin takes long over the second
    has_the_first, has_a_newer_one = asyncio.Event(), asyncio.Event()

    async def store(uri: str, text: str) -> None:
        if uri == NOTE:
            has_the_first.set()
            await has_a_newer_one.wait()
        update(storage, uri, text)

    register(registry, store)
    sources = {file_uri: in_the_batch, NOTE: "Second"}
    batch = asyncio.create_task(ingest(pipeline, sent=sources))
    await has_the_first.wait()
    assert read_notes(storage, file_uri) == [(in_the_batch or THE_FILE, in_the_batch)]

    # When the first is ingested again before the batch ends
    await ingest(pipeline, sent={file_uri: meanwhile})
    has_a_newer_one.set()
    await batch

    # Then the record is of that one, with its text if it was sent in
    assert read_notes(storage, file_uri) == [(meanwhile or THE_FILE, meanwhile)]


@pytest.mark.asyncio
async def test_a_file_leaves_a_text_that_another_plugin_stored_meanwhile(
    storage: StorageAdapter,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given one plugin that ends up with the file, and one that does with the text
    def store_as(plugin: str, seconds: dict[str, float]) -> None:
        async def store(uri: str, text: str) -> None:
            await asyncio.sleep(seconds[text])
            storage.delete_by_uri(uri, plugin, "note")
            save_record(storage, uri, plugin=plugin)

        register(registry, store, plugin)

    store_as("first", {"Sent": 0, THE_FILE: 0.1})
    store_as("second", {"Sent": 0.05, THE_FILE: 0})

    # When both are ingested at once
    await asyncio.gather(
        ingest(pipeline, file_uri), ingest(pipeline, sent={file_uri: "Sent"})
    )

    # Then only the second still has its copy
    assert storage.read_sent_texts(file_uri) == {"second": "Sent"}
