"""A text that was sent in is kept with the record that was made from it."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest
from ingesting import another_program_writing, ingest
from stand_ins import StandInProcessor
from stored import keep_text, read_records, save_record

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.plugins import IngestionBundle, IngestionEvent
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import (
    SENT_TEXT,
    RecordDraft,
    RecordKey,
    RecordStore,
    SentText,
)
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore

NOTE = "note://1"

# What a record is made from if no text was sent in.
THE_FILE = "the file"

# Stores the source with a URI, given its text or ``THE_FILE``.
Store = Callable[[RecordStore, str, str], Awaitable[object]]


class StepFailedError(Exception):
    """A plugin reports that it couldn't finish a source, and goes on."""


class StoringPlugin(StandInProcessor):
    """Stores each source in the way that a test gives it."""

    def __init__(self, store: Store, name: str) -> None:
        super().__init__(name)
        self._store = store

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        for uri in bundle.uris:
            try:
                await self._store(
                    bundle.records, uri, bundle.contents.get(uri, THE_FILE)
                )
            except StepFailedError as error:
                bundle.failures[uri] = str(error)
        return await super().process_bundle(bundle)


def register(registry: PluginRegistry, store: Store, name: str = "notes") -> None:
    registry.register(StoringPlugin(store, name), semantic_types=["*"])


@pytest.fixture
def file_uri(page: Path) -> str:
    """The URI of a file. A text can be sent in for it too."""
    return page.as_uri()


async def save(records: RecordStore, uri: str, text: str) -> int:
    """Save a note that is made from a text, in place of the one with its URI."""
    return await save_record(records, uri, {"made_from": text})


async def save_sent(records: RecordStore, uri: str, text: str) -> int:
    """Save a note as it is after its text was sent in."""
    note = await save(records, uri, text)
    await keep_text(records, uri, "notes", text)
    return note


async def add_and_remove(records: RecordStore, uri: str, text: str) -> None:
    """Make a record of another type from a text, and only then remove the old one."""
    await save_record(records, uri, {"made_from": text}, record_type="memo")
    await records.delete(RecordKey(uri, "notes", "note"))


async def remove_and_add(records: RecordStore, uri: str, text: str) -> None:
    """Remove the old note, and make a new one from a text."""
    await records.delete(RecordKey(uri, "notes", "note"))
    await save(records, uri, text)


def read_notes(records: SqliteRecordStore, uri: str) -> list[tuple[str, str | None]]:
    """What each record was made from, and the text that is kept with it."""
    return [
        (record.metadata["made_from"], record.metadata.get(SENT_TEXT))
        for record in read_records(records)
        if (record.uri, record.plugin) == (uri, "notes")
    ]


# --- What a store does with them ---


@pytest.fixture
def draft() -> RecordDraft:
    """A note that replaces the one which a test saved before."""
    key = RecordKey(NOTE, "notes", "note")
    return RecordDraft(key=key, metadata={"made_from": "New"}, content_hash="")


@pytest.mark.parametrize("text", ["New", None], ids=["sent in", "read"])
async def test_a_record_is_saved_with_its_text(
    records: SqliteRecordStore, draft: RecordDraft, text: str | None
) -> None:
    # Given a text that is newer than what the next record knows of
    await save_sent(records, NOTE, "Newer")

    # When that record is saved with its own text, or without any
    sent = SentText(text, replaces={"notes": "Old"})
    saved = await records.save(replace(draft, sent=sent))

    # Then the store has what goes with the record
    assert saved.sent_text == text
    assert read_notes(records, NOTE) == [("New", text)]


async def test_a_save_that_says_nothing_of_a_text_tells_which_one_there_is(
    records: SqliteRecordStore, draft: RecordDraft
) -> None:
    # Given a record with a text
    await save_sent(records, NOTE, "Sent")

    # When it is replaced by a record that says nothing of it, then the text stays
    saved = await records.save(draft)
    assert saved.sent_text == "Sent"
    assert read_notes(records, NOTE) == [("New", "Sent")]


@pytest.mark.parametrize(
    ("known", "left"), [("Stored", "New"), ("Older", "Stored")], ids=["known", "newer"]
)
@pytest.mark.parametrize("way", ["keep", "delete", "make a segment"])
async def test_a_newer_text_stays_when_no_whole_record_is_saved(
    records: RecordStore, draft: RecordDraft, known: str, left: str, way: str
) -> None:
    # Given a text with two records of a plugin
    await save_sent(records, NOTE, "Stored")
    other = await save_record(records, NOTE, {"made_from": "-"}, record_type="memo")
    sent = SentText("New", replaces={"notes": known})

    # When a text comes that replaces this one or an older one, without a new record
    if way == "keep":
        await records.keep_sent_text(NOTE, "notes", sent)
    elif way == "delete":
        await records.delete(draft.key, sent)
    else:
        await records.save(replace(draft, parent_id=other, sent=sent))

    # Then only the text that it knows of is replaced
    assert await records.sent_texts_at(NOTE) == {"notes": left}


@pytest.mark.parametrize(
    ("text", "left"), [("New", "New"), (None, "Stored")], ids=["sent in", "read"]
)
async def test_the_end_of_a_payload_makes_room_for_a_text(
    records: RecordStore, text: str | None, left: str
) -> None:
    # Given a record with a text, and another that has a payload of its own
    await save_sent(records, NOTE, "Stored")
    own = {"local_payload": "Summary"}
    await save_record(records, NOTE, own, record_type="memo")

    # When the one with the payload is deleted
    sent = SentText(text, replaces={"notes": "Stored"})
    await records.delete(RecordKey(NOTE, "notes", "memo"), sent)

    # Then a new text has its place, and nothing ends the stored one without it
    assert await records.sent_texts_at(NOTE) == {"notes": left}


async def test_a_segment_brings_no_text(
    records: RecordStore, draft: RecordDraft
) -> None:
    # Given a whole record
    whole = await save_record(records, NOTE, {"made_from": "-"}, record_type="memo")
    segment = replace(draft, parent_id=whole, sent=SentText("New", replaces={}))

    # When a segment is saved with a text, and then saved again
    for _ in range(2):
        saved = await records.save(segment)

        # Then the text isn't kept, because the segment is only a part of it
        assert saved.is_segment
        assert saved.sent_text is None


@pytest.mark.parametrize(
    ("known", "left"),
    [("Stored", {"notes": "New"}), ("Older", {"notes": "New", "others": "Stored"})],
    ids=["known", "newer"],
)
async def test_another_plugins_copy_goes_if_it_is_the_one_that_is_replaced(
    records: RecordStore, draft: RecordDraft, known: str, left: dict[str, str]
) -> None:
    # Given the record of another plugin, with a text
    await save_record(records, NOTE, plugin="others")
    await keep_text(records, NOTE, "others", "Stored")

    # When a record is saved with a text that replaces this one or an older one
    sent = SentText("New", replaces={"others": known})
    await records.save(replace(draft, sent=sent))

    # Then only the copy that it knows of is gone
    assert await records.sent_texts_at(NOTE) == left


# --- One ingest at a time ---


@pytest.mark.parametrize("text", ["Stored", "Newer"], ids=["same", "newer"])
@pytest.mark.parametrize("store", [add_and_remove, remove_and_add])
async def test_a_text_is_kept_with_the_record_that_replaces_another(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    store: Store,
    text: str,
) -> None:
    # Given a stored text, and a plugin that stores a new record each time
    await save_sent(records, NOTE, "Stored")

    register(registry, store)

    # When a text is sent in again
    await ingest(pipeline, sent={NOTE: text})

    # Then it is kept with the new record
    assert read_notes(records, NOTE) == [(text, text)]


@pytest.mark.parametrize("failure", [RuntimeError, StepFailedError])
async def test_a_failure_after_storing_keeps_the_new_text(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    failure: type[Exception],
) -> None:
    # Given a stored text, and a plugin that stores the next one and then fails
    await save_sent(records, NOTE, "Stored")

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save(records, uri, text)
        raise failure("broken")

    register(registry, store)

    # When a newer text is sent in, then it is kept
    await ingest(pipeline, sent={NOTE: "Newer"})
    assert read_notes(records, NOTE) == [("Newer", "Newer")]


@pytest.mark.parametrize("failure", [RuntimeError, StepFailedError])
async def test_a_failure_leaves_no_old_text_on_the_record_of_a_file(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    failure: type[Exception],
) -> None:
    # Given a text that was sent in for a file, and a plugin that fails after it
    # replaced the record
    await save_sent(records, file_uri, "Stored")

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await add_and_remove(records, uri, text)
        raise failure("broken")

    register(registry, store)

    # When the file is ingested, then its record doesn't get the old text
    await ingest(pipeline, file_uri)
    assert read_notes(records, file_uri) == [(THE_FILE, None)]


async def try_in_vain(records: RecordStore, uri: str) -> None:
    """Try to save a note that can't be stored."""
    with suppress(TypeError):
        await save_record(records, uri, {"made_from": object()})


async def test_a_second_try_keeps_the_new_text(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a stored text, and a plugin that needs two tries to store the next one
    await save_sent(records, NOTE, "Stored")

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await try_in_vain(records, uri)
        await save(records, uri, text)

    register(registry, store)

    # When a newer text is sent in, then it is kept
    await ingest(pipeline, sent={NOTE: "Newer"})
    assert read_notes(records, NOTE) == [("Newer", "Newer")]


async def test_a_text_whose_record_cannot_be_stored_is_not_kept(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given the record of a file, and a plugin that can't store the next one
    await save(records, file_uri, THE_FILE)

    async def store(records: RecordStore, uri: str, _text: str) -> None:
        await try_in_vain(records, uri)
        raise StepFailedError("not stored")

    register(registry, store)

    # When a text is sent in for the file, then the file's record doesn't get it
    await ingest(pipeline, sent={file_uri: "Newer"})
    assert read_notes(records, file_uri) == [(THE_FILE, None)]


async def test_an_old_text_goes_if_a_file_cannot_be_stored_a_second_time(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given a text that was sent in for a file, and a plugin that stores the file,
    # and then can't store it again
    await save_sent(records, file_uri, "Sent")

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save(records, uri, text)
        await try_in_vain(records, uri)

    register(registry, store)

    # When the file is ingested, then the text is gone
    await ingest(pipeline, file_uri)
    assert read_notes(records, file_uri) == [(THE_FILE, None)]


@pytest.mark.parametrize("text", ["Sent", None], ids=["text", "file"])
async def test_a_plugin_with_nothing_new_waits_for_no_other_program(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    text: str | None,
) -> None:
    # Given a stored text or file, and a plugin that skips what it knows
    if text:
        await save_sent(records, file_uri, text)
    else:
        await save(records, file_uri, THE_FILE)

    async def skip(_records: RecordStore, _uri: str, _text: str) -> None:
        pass

    register(registry, skip)

    # When the same is ingested again while another program is writing
    with another_program_writing(records):
        outcome = await ingest(pipeline, sent={file_uri: text})

    # Then there is nothing to change, so nothing to wait for
    assert outcome.plugin_errors == {}


# --- Helper records ---


async def test_a_text_outlives_a_record_of_the_plugins_progress(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a plugin that stores its progress next to its record for a while
    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save_record(records, uri, record_type="progress")
        await save(records, uri, text)
        await save_record(records, uri, {"done": True}, record_type="progress")
        await records.delete(RecordKey(uri, "notes", "progress"))

    register(registry, store)

    # When a text is sent in, then it is kept with the record that is left
    await ingest(pipeline, sent={NOTE: "First"})
    assert read_notes(records, NOTE) == [("First", "First")]


@pytest.mark.parametrize("sent", ["Sent", None], ids=["text", "file"])
async def test_a_text_outlives_a_copy_that_the_plugin_kept_for_a_while(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    sent: str | None,
) -> None:
    # Given a plugin that keeps the raw text until it has stored its record
    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save_record(records, uri, {"local_payload": text}, record_type="raw")
        await save(records, uri, text)
        await records.delete(RecordKey(uri, "notes", "raw"))

    register(registry, store)

    # When a source is ingested, then its text is kept if it was sent in
    await ingest(pipeline, sent={file_uri: sent})
    assert read_notes(records, file_uri) == [(sent or THE_FILE, sent)]


async def test_a_text_that_arrives_meanwhile_outlives_a_helper_record(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given a plugin that marks its progress while it reads a file, and then skips it
    is_reading, has_the_text = asyncio.Event(), asyncio.Event()

    async def store(records: RecordStore, uri: str, text: str) -> None:
        if text == "Sent":
            await save(records, uri, text)
            return
        await save_record(records, uri, record_type="progress")
        is_reading.set()
        await has_the_text.wait()
        await records.delete(RecordKey(uri, "notes", "progress"))
        raise RuntimeError("nothing to do")

    register(registry, store)

    # When a text is sent in for the file meanwhile
    reading = asyncio.create_task(ingest(pipeline, file_uri))
    await is_reading.wait()
    await ingest(pipeline, sent={file_uri: "Sent"})
    has_the_text.set()
    await reading

    # Then the text is kept with its record
    assert read_notes(records, file_uri) == [("Sent", "Sent")]


@pytest.mark.parametrize("key", ["part", "local_payload"])
async def test_a_text_moves_off_a_record_that_becomes_a_segment(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    key: str,
) -> None:
    # Given a plugin that stores the parts before the record that they belong to
    async def store(records: RecordStore, uri: str, text: str) -> None:
        parts = {
            f"part {number}": {key: word} for number, word in enumerate(text.split())
        }
        for record_type, part in parts.items():
            await save_record(records, uri, part, record_type=record_type)
        whole = await save(records, uri, text)
        for record_type, part in parts.items():
            await save_record(
                records, uri, part, record_type=record_type, parent_id=whole
            )

    register(registry, store)

    # When a text is sent in
    await ingest(pipeline, sent={NOTE: "One two"})

    # Then the whole record has the text, and the parts don't
    one, two, whole = read_records(records)
    assert (one.metadata, two.metadata) == ({key: "One"}, {key: "two"})
    assert whole.metadata == {"made_from": "One two", SENT_TEXT: "One two"}
    assert one.parent_id == two.parent_id == whole.id


@pytest.mark.parametrize("fails", [False, True], ids=["done", "fails"])
async def test_a_file_takes_no_text_from_a_record_that_becomes_a_segment(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    *,
    fails: bool,
) -> None:
    # Given a text that was sent in for a file, and a plugin that makes its record a
    # part of a new one
    await save_sent(records, file_uri, "Sent")

    async def store(records: RecordStore, uri: str, text: str) -> None:
        new = {"made_from": text}
        whole = await save_record(records, uri, new, record_type="whole")
        await save_record(records, uri, {"made_from": "old"}, parent_id=whole)
        if fails:
            raise RuntimeError("broken")

    register(registry, store)

    # When the file is ingested, then neither record has the text
    await ingest(pipeline, file_uri)
    old, whole = read_records(records)
    assert old.parent_id == whole.id
    assert read_notes(records, file_uri) == [("old", None), (THE_FILE, None)]


async def test_a_text_moves_off_a_new_segment_outside_an_ingest(
    records: SqliteRecordStore,
) -> None:
    # Given a record with a text, and one without
    await save_sent(records, NOTE, "Sent")
    second = await save_record(records, NOTE, {"made_from": "Sent"}, record_type="memo")

    # When the first becomes a segment of the second, and nothing is being ingested
    await save_record(records, NOTE, {"made_from": "a part"}, parent_id=second)

    # Then the second has the text
    assert read_notes(records, NOTE) == [("a part", None), ("Sent", "Sent")]


async def test_a_text_is_deleted_with_the_last_record(
    records: SqliteRecordStore,
) -> None:
    # Given a text, and another record of the same plugin
    await save_sent(records, NOTE, "Stored")
    await save_record(records, NOTE, {"made_from": "a part"}, record_type="fact")

    # When the first record is deleted, and nothing is being ingested
    await records.delete(RecordKey(NOTE, "notes", "note"))

    # Then the other one has the text
    assert read_notes(records, NOTE) == [("a part", "Stored")]

    # And when that is deleted too, then the text is gone
    await records.delete(RecordKey(NOTE, "notes", "fact"))
    assert await records.sent_texts_at(NOTE) == {}


# --- Several plugins ---


async def test_a_text_moves_to_the_record_of_another_plugin(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given one plugin that gives up, and one that stores its record meanwhile
    is_stored = asyncio.Event()

    async def give_up(records: RecordStore, uri: str, _text: str) -> None:
        await save_record(records, uri, plugin="drafts")
        await is_stored.wait()
        await records.delete(RecordKey(uri, "drafts", "note"))

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save(records, uri, text)
        is_stored.set()

    register(registry, give_up, "drafts")
    register(registry, store)

    # When a text is sent in for both, then it is kept with the record that there is
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert read_notes(records, NOTE) == [("Sent", "Sent")]


async def test_a_plugin_that_stores_nothing_leaves_other_records_alone(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a record of one plugin, and a second plugin that fails after it deleted
    # its own, which had a text
    await save(records, NOTE, "elsewhere")
    await save_record(records, NOTE, {"local_payload": "Old"}, plugin="copies")

    async def give_up(records: RecordStore, uri: str, _text: str) -> None:
        await records.delete(RecordKey(uri, "copies", "note"))
        raise RuntimeError("broken")

    register(registry, give_up, "copies")

    # When a text is sent in, then the first plugin's record doesn't get it
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert read_notes(records, NOTE) == [("elsewhere", None)]


@pytest.mark.parametrize("way", ["updates", "replaces", "adds a parent"])
async def test_a_plugin_with_a_payload_leaves_the_text_to_another(
    records: RecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    way: str,
) -> None:
    # Given a plugin that starts with a draft and ends with a text of its own
    is_stored = asyncio.Event()
    own = {"local_payload": "Summary"}

    async def summarize(records: RecordStore, uri: str, _text: str) -> None:
        draft = RecordKey(uri, "summaries", "draft")
        save_draft = partial(
            save_record, records, uri, plugin="summaries", record_type="draft"
        )
        await save_draft()
        await is_stored.wait()
        if way == "updates":
            await save_draft(own)
            return
        summary = await save_record(records, uri, own, plugin="summaries")
        if way == "replaces":
            await records.delete(draft)
        else:
            await save_draft({}, parent_id=summary)

    # And one that keeps no text
    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save(records, uri, text)
        is_stored.set()

    register(registry, summarize, "summaries")
    register(registry, store)

    # When a text is sent in for both, then it is kept with the second one's record
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert await records.sent_texts_at(NOTE) == {"notes": "Sent"}


async def test_a_text_that_one_plugin_skips_is_kept(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a stored text, and a summary of it by another plugin
    await save_sent(records, NOTE, "Sent")
    own = {"local_payload": "Summary"}
    await save_record(records, NOTE, own, plugin="summaries")
    is_summarized = asyncio.Event()

    # And that only the summary is written again
    async def skip(_records: RecordStore, _uri: str, _text: str) -> None:
        await is_summarized.wait()

    async def summarize(records: RecordStore, uri: str, _text: str) -> None:
        await save_record(records, uri, own, plugin="summaries")
        is_summarized.set()

    register(registry, skip)
    register(registry, summarize, "summaries")

    # When the text is sent in with another end, then it is the one that is kept
    await ingest(pipeline, sent={NOTE: "Sent\n"})
    assert read_notes(records, NOTE) == [("Sent", "Sent\n")]


async def test_a_second_text_replaces_the_first_next_to_a_plugin_with_its_own(
    records: RecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given two plugins that replace their record each time, of which the first also
    # keeps the text by itself
    async def copy(records: RecordStore, uri: str, text: str) -> None:
        await asyncio.sleep(0)  # The other plugin starts before this one stores.
        await records.delete(RecordKey(uri, "copies", "note"))
        await save_record(records, uri, {"local_payload": text}, plugin="copies")

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await asyncio.sleep(0)
        await remove_and_add(records, uri, text)

    register(registry, copy, "copies")
    register(registry, store)

    # When two texts are sent in for one URI, one after the other
    for text in ("First.", "Second."):
        await ingest(pipeline, sent={NOTE: text})

    # Then the second one is kept
    assert await records.sent_texts_at(NOTE) == {"notes": "Second."}


@pytest.mark.parametrize("way", ["deleted", "payload"])
async def test_each_plugin_has_its_own_copy_of_the_text(
    records: RecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    way: str,
) -> None:
    # Given a text that two plugins stored
    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save(records, uri, text)

    async def store_too(records: RecordStore, uri: str, _text: str) -> None:
        await save_record(records, uri, plugin="others")

    register(registry, store_too, "others")
    register(registry, store)
    await ingest(pipeline, sent={NOTE: "Sent"})
    assert await records.sent_texts_at(NOTE) == {"others": "Sent", "notes": "Sent"}

    # When the record of one is deleted or gets a text of its own
    if way == "deleted":
        await records.delete(RecordKey(NOTE, "others", "note"))
    else:
        await save_record(records, NOTE, {"local_payload": "Own"}, plugin="others")

    # Then the other still has the text
    assert await records.sent_texts_at(NOTE) == {"notes": "Sent"}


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
async def test_the_text_that_is_kept_is_the_one_that_was_stored_last(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    earlier: str | None,
    seconds: dict[str, float],
    last: str,
) -> None:
    # Given a plugin that takes longer for one source than for the other
    if earlier:
        await save_sent(records, file_uri, earlier)

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await asyncio.sleep(seconds[text])
        await save(records, uri, text)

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
    assert read_notes(records, file_uri) == [(last, kept)]


@pytest.mark.parametrize("sent", ["First", None], ids=["text", "file"])
async def test_a_record_that_is_stored_twice_has_its_own_text(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    sent: str | None,
) -> None:
    # Given a plugin that stores a draft, works on it, and stores the result
    has_a_draft, has_the_second = asyncio.Event(), asyncio.Event()

    async def store(records: RecordStore, uri: str, text: str) -> None:
        await save(records, uri, text)
        if text != "Second":
            has_a_draft.set()
            await has_the_second.wait()
        await save(records, uri, text)

    register(registry, store)

    # When another text is sent in between the draft and the result
    first = asyncio.create_task(ingest(pipeline, sent={file_uri: sent}))
    await has_a_draft.wait()
    await ingest(pipeline, sent={file_uri: "Second"})
    has_the_second.set()
    await first

    # Then the text of the draft's own ingest is kept, or none for a file
    assert read_notes(records, file_uri) == [(sent or THE_FILE, sent)]


@pytest.mark.parametrize(
    ("in_the_batch", "meanwhile"),
    [("First", None), ("First", "Newer"), (None, "Newer")],
    ids=["text, then file", "text, then text", "file, then text"],
)
async def test_the_end_of_a_batch_leaves_what_was_stored_meanwhile(
    records: SqliteRecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
    in_the_batch: str | None,
    meanwhile: str | None,
) -> None:
    # Given a batch of two sources, where the plugin takes long over the second
    has_the_first, has_a_newer_one = asyncio.Event(), asyncio.Event()

    async def store(records: RecordStore, uri: str, text: str) -> None:
        if uri == NOTE:
            has_the_first.set()
            await has_a_newer_one.wait()
        await save(records, uri, text)

    register(registry, store)
    sources = {file_uri: in_the_batch, NOTE: "Second"}
    batch = asyncio.create_task(ingest(pipeline, sent=sources))
    await has_the_first.wait()
    assert read_notes(records, file_uri) == [(in_the_batch or THE_FILE, in_the_batch)]

    # When the first is ingested again before the batch ends
    await ingest(pipeline, sent={file_uri: meanwhile})
    has_a_newer_one.set()
    await batch

    # Then the record is of that one, with its text if it was sent in
    assert read_notes(records, file_uri) == [(meanwhile or THE_FILE, meanwhile)]


async def test_a_file_leaves_a_text_that_another_plugin_stored_meanwhile(
    records: RecordStore,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    file_uri: str,
) -> None:
    # Given one plugin that ends up with the file, and one that does with the text
    def store_as(plugin: str, seconds: dict[str, float]) -> None:
        async def store(records: RecordStore, uri: str, text: str) -> None:
            await asyncio.sleep(seconds[text])
            await records.delete(RecordKey(uri, plugin, "note"))
            await save_record(records, uri, plugin=plugin)

        register(registry, store, plugin)

    store_as("first", {"Sent": 0, THE_FILE: 0.1})
    store_as("second", {"Sent": 0.05, THE_FILE: 0})

    # When both are ingested at once
    await asyncio.gather(
        ingest(pipeline, file_uri), ingest(pipeline, sent={file_uri: "Sent"})
    )

    # Then only the second still has its copy
    assert await records.sent_texts_at(file_uri) == {"second": "Sent"}


class SlowToTidyUp(StandInProcessor):
    """Saves a raw record and a note, and deletes the raw one when it is told to."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.has_saved = asyncio.Event()
        self.may_delete = asyncio.Event()

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        for uri, text in bundle.contents.items():
            if text == "Skipped":
                continue
            raw = {"local_payload": text}
            await save_record(
                bundle.records, uri, raw, record_type="raw", plugin=self.name
            )
            await save_record(
                bundle.records, uri, {"made_from": text}, plugin=self.name
            )
            self.has_saved.set()
            await self.may_delete.wait()
            await bundle.records.delete(RecordKey(uri, self.name, "raw"))
        return await super().process_bundle(bundle)


async def test_a_text_gets_its_place_when_another_ingest_has_dropped_it(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a text that is stored, and is sent in again
    plugin = SlowToTidyUp("notes")
    registry.register(plugin, semantic_types=["*"])
    plugin.may_delete.set()
    await ingest(pipeline, sent={NOTE: "Sent"})
    plugin.may_delete.clear()
    plugin.has_saved.clear()
    again = asyncio.create_task(ingest(pipeline, sent={NOTE: "Sent"}))
    await plugin.has_saved.wait()

    # When another text, which the plugin skips, ends the first before the raw record
    # is deleted
    await ingest(pipeline, sent={NOTE: "Skipped"})
    plugin.may_delete.set()
    await again

    # Then the note has the text that it is made from
    assert read_notes(records, NOTE) == [("Sent", "Sent")]


async def test_a_text_that_comes_back_meanwhile_outlives_an_older_record(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given a text with a kind of record that a plugin has given up
    await save_record(records, NOTE, {"made_from": "First"}, record_type="memo")
    await keep_text(records, NOTE, "notes", "First")
    second_is_saved, first_is_back, second_is_done = (asyncio.Event() for _ in "123")

    async def store(records: RecordStore, uri: str, text: str) -> None:
        raw = {"local_payload": text}
        await save_record(records, uri, raw, record_type="raw")
        await save(records, uri, text)
        if text == "Second":
            second_is_saved.set()
            await first_is_back.wait()
        await records.delete(RecordKey(uri, "notes", "raw"))
        if text == "First":
            first_is_back.set()
            await second_is_done.wait()
        await records.delete(RecordKey(uri, "notes", "memo"))
        second_is_done.set()

    register(registry, store)

    # When the text comes once more, before the ingest of a second one has deleted
    # what the plugin stored before
    second = asyncio.create_task(ingest(pipeline, sent={NOTE: "Second"}))
    await second_is_saved.wait()
    await asyncio.gather(second, ingest(pipeline, sent={NOTE: "First"}))

    # Then the note has the text that it is made from
    assert read_notes(records, NOTE) == [("First", "First")]


async def test_a_deletion_leaves_the_text_of_another_plugin(
    records: SqliteRecordStore, registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    # Given two plugins that have stored a text
    note_is_saved = asyncio.Event()

    async def save_and_tell(records: RecordStore, uri: str, text: str) -> None:
        await save(records, uri, text)
        note_is_saved.set()

    slow = SlowToTidyUp("others")
    registry.register(slow, semantic_types=["*"])
    register(registry, save_and_tell)
    slow.may_delete.set()
    await ingest(pipeline, sent={NOTE: "First"})

    # When a second text comes, and then the first once more, before one of the plugins
    # deletes its raw record
    slow.may_delete.clear()
    slow.has_saved.clear()
    second = asyncio.create_task(ingest(pipeline, sent={NOTE: "Second"}))
    await slow.has_saved.wait()
    note_is_saved.clear()
    once_more = asyncio.create_task(ingest(pipeline, sent={NOTE: "First"}))
    await note_is_saved.wait()
    slow.may_delete.set()
    await asyncio.gather(second, once_more)

    # Then the other plugin's note still has the text that it is made from
    assert read_notes(records, NOTE) == [("First", "First")]
