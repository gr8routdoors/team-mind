"""How a store keeps a text that was sent in, with what a plugin made from it."""

from dataclasses import replace

import pytest
from stored import keep_text, save_record

from team_mind_mcp.storage import RecordDraft, RecordKey, RecordStore, SentText

NOTE = "note://1"


async def save_sent(records: RecordStore, text: str) -> None:
    """Save a note as it is after its text was sent in."""
    await save_record(records, NOTE, {"made_from": text})
    await keep_text(records, NOTE, "notes", text)


@pytest.fixture
def draft() -> RecordDraft:
    """A note that replaces the one which a test saved before."""
    key = RecordKey(NOTE, "notes", "note")
    return RecordDraft(key=key, metadata={"made_from": "New"}, content_hash="")


@pytest.mark.parametrize("text", ["New", None], ids=["sent in", "read"])
async def test_a_record_is_saved_with_its_text(
    records: RecordStore, draft: RecordDraft, text: str | None
) -> None:
    # Given a text that is newer than what the next record knows of
    await save_sent(records, "Newer")

    # When that record is saved with its own text, or without any
    sent = SentText(text, replaces={"notes": "Old"})
    saved = await records.save(replace(draft, sent=sent))

    # Then the store has what goes with the record
    assert saved.sent_text == text
    [note] = await records.documents_at(NOTE)
    assert (note.metadata, note.sent_text) == ({"made_from": "New"}, text)


async def test_a_save_that_says_nothing_of_a_text_tells_which_one_there_is(
    records: RecordStore, draft: RecordDraft
) -> None:
    # Given a record with a text
    await save_sent(records, "Sent")

    # When it is replaced by a record that says nothing of it, then the text stays
    saved = await records.save(draft)
    assert saved.sent_text == "Sent"
    [note] = await records.documents_at(NOTE)
    assert (note.metadata, note.sent_text) == ({"made_from": "New"}, "Sent")


@pytest.mark.parametrize(
    ("known", "left"), [("Stored", "New"), ("Older", "Stored")], ids=["known", "newer"]
)
@pytest.mark.parametrize("way", ["keep", "delete", "make a segment"])
async def test_a_newer_text_stays_when_no_whole_record_is_saved(
    records: RecordStore, draft: RecordDraft, known: str, left: str, way: str
) -> None:
    # Given a text with two records of a plugin
    await save_sent(records, "Stored")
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
    await save_sent(records, "Stored")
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
