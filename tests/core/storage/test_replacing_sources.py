"""Tests for putting a source in place of its old version, as one step."""

from functools import partial

import pytest
from stored import (
    ANY_VECTOR,
    find_all,
    find_nearest,
    find_uris,
    hide,
    keep_text,
    rate,
    save_parent,
    save_record,
    show,
    vector,
)

from team_mind_mcp.storage import (
    DocumentDraft,
    RecordDraft,
    RecordKey,
    RecordStore,
    SavedSource,
    SegmentDraft,
    SourceChangedError,
    SourceDraft,
    StoredSegment,
)

SOURCE = RecordKey("file:///a", "notes", "document")


def draft(
    *texts: str,
    key: RecordKey = SOURCE,
    takes_over: dict[str, int] | None = None,
    starting_score: float = 0.5,
) -> SourceDraft:
    """A source with a segment for each text. ``takes_over`` has old ids by text."""
    old_ids = takes_over or {}
    return SourceDraft(
        DocumentDraft(
            key=key, metadata={"title": texts[0]}, content_hash=" ".join(texts)
        ),
        [
            SegmentDraft(
                RecordDraft(
                    key=RecordKey(f"{key.uri}#{text}", key.plugin, "note"),
                    metadata={"text": text},
                    content_hash=text,
                    vector=ANY_VECTOR,
                    starting_score=starting_score,
                    half_life_days=30,
                ),
                takes_over=old_ids.get(text),
            )
            for text in texts
        ],
    )


async def store_source(records: RecordStore, source: SourceDraft) -> SavedSource:
    """Put a source in place of whatever is stored under its key."""
    old = await records.find_source(source.document.key)
    return await records.replace_source(source, replacing=old.revision)


# --- Finding what is stored ---


async def test_a_source_is_found_with_all_of_its_segments(
    records: RecordStore,
) -> None:
    # Given a source with a hidden segment, and another plugin's source at its URI
    saved = await store_source(records, draft("one", "two"))
    one, two = saved.segment_ids
    await hide(records, one)
    await store_source(
        records, draft("three", key=RecordKey(SOURCE.uri, "other", "document"))
    )

    # When it is looked up
    found = await records.find_source(SOURCE)

    # Then it has its own segments, in order, and the hidden one too
    [version] = found.versions
    assert (version.id, version.content_hash) == (saved.document_id, "one two")
    assert found.segments == [
        StoredSegment(id=one, record_type="note", metadata={"text": "one"}),
        StoredSegment(id=two, record_type="note", metadata={"text": "two"}),
    ]


async def test_a_source_that_is_not_stored_is_found_empty(
    records: RecordStore,
) -> None:
    found = await records.find_source(SOURCE)

    assert (found.versions, found.segments) == ([], [])


# --- Replacing it ---


async def test_a_new_version_takes_the_place_of_the_old_one(
    records: RecordStore,
) -> None:
    # Given a stored source
    old = await store_source(records, draft("one", "two"))

    # When a new version replaces it
    new = await store_source(records, draft("two", "three"))

    # Then only the new one can be read under its URI
    assert new.document_id != old.document_id
    [document] = await records.documents_at(SOURCE.uri)
    assert (document.id, document.metadata) == (new.document_id, {"title": "two"})
    assert [segment.id for segment in document.segments] == new.segment_ids

    # And a search finds its segments, and nothing of the old one
    found = await find_nearest(records)
    assert {segment.uri for segment in found} == {"file:///a#two", "file:///a#three"}
    for segment in found:
        assert segment.parent_id == new.document_id
        assert (segment.score, segment.half_life_days) == (0.5, 30)


async def test_an_old_version_stays_if_the_new_one_cannot_be_stored(
    records: RecordStore,
) -> None:
    # Given a stored source, and a new version whose last segment is no JSON
    await store_source(records, draft("one", "two"))
    before = await records.documents_at(SOURCE.uri)
    new = draft("one", "three")
    new.segments[-1].record.metadata["text"] = object()

    # When it is to replace the old one, then that fails
    with pytest.raises(TypeError):
        await store_source(records, new)

    # And the old one is as it was
    assert await records.documents_at(SOURCE.uri) == before
    assert set(await find_uris(records)) == {"file:///a#one", "file:///a#two"}


async def test_a_segment_takes_over_a_record_of_another_document(
    records: RecordStore,
) -> None:
    # Given a rated record of another document, with the URI of a segment
    other = await save_parent(records)
    moved = await save_record(
        records, "file:///a#one", near=vector(0.0, 1.0), parent_id=other
    )
    await rate(records, moved, 4)

    # When the source with that segment is stored
    saved = await store_source(records, draft("one"))

    # Then the older record belongs to it, with the new content
    assert saved.segment_ids == [moved]
    [record] = await find_nearest(records)
    assert (record.parent_id, record.metadata) == (saved.document_id, {"text": "one"})
    assert record.distance == pytest.approx(0, abs=1e-6)

    # And it keeps its rating, which now fades as the source says
    assert record.half_life_days == 30
    assert (await rate(records, moved, 4)).ratings == 2


def test_two_segments_with_the_same_key_are_refused() -> None:
    message = "2 segments of type 'note' have the same URI 'file:///a#one'"

    with pytest.raises(ValueError, match=message):
        draft("one", "two", "one")


# --- Another program stores it too ---


async def test_a_source_that_has_changed_meanwhile_is_left_alone(
    records: RecordStore,
) -> None:
    # Given what was found before anything was stored, and after that
    before = await records.find_source(SOURCE)
    await store_source(records, draft("one"))
    first = await records.find_source(SOURCE)

    # When the same text is stored once more, which makes it another version
    await store_source(records, draft("one"))
    stored = await records.documents_at(SOURCE.uri)

    # Then neither of the two can be replaced any more
    for outdated in (before, first):
        with pytest.raises(SourceChangedError):
            await records.replace_source(draft("two"), replacing=outdated.revision)
    assert await records.documents_at(SOURCE.uri) == stored


async def test_a_record_that_is_updated_in_place_has_changed_too(
    records: RecordStore,
) -> None:
    # Given an ordinary record that was looked up
    save = partial(save_record, records, SOURCE.uri, record_type=SOURCE.record_type)
    await save(content_hash="old")
    found = await records.find_source(SOURCE)

    # When it is updated, then it can no longer be replaced
    await save(content_hash="new")
    with pytest.raises(SourceChangedError):
        await records.replace_source(draft("one"), replacing=found.revision)


async def test_what_is_stored_under_other_keys_changes_nothing(
    records: RecordStore,
) -> None:
    # Given a source that was looked up
    await store_source(records, draft("one"))
    found = await records.find_source(SOURCE)

    # When another type, another plugin and another URI get something
    await save_record(records, SOURCE.uri, record_type="summary")
    await save_record(records, SOURCE.uri, plugin="other", record_type="document")
    await save_record(records, "file:///b", record_type="document")

    # Then it can still be replaced
    await records.replace_source(draft("two"), replacing=found.revision)


# --- The feedback on its segments ---


async def test_a_segment_takes_over_the_feedback_on_the_old_one(
    records: RecordStore,
) -> None:
    # Given a source of which the second segment is rated and hidden
    old = await store_source(records, draft("one", "two"))
    rated = old.segment_ids[1]
    await rate(records, rated, 4, reason="right")
    given = await hide(records, rated)

    # When a new version takes that segment over under another name
    source = draft(
        "new",
        "one",
        takes_over={"new": rated, "one": old.segment_ids[0]},
        starting_score=2.0,
    )
    new, unrated = (await store_source(records, source)).segment_ids

    # Then the new segment is hidden, and the one that nobody rated has its own score
    [document] = await records.documents_at(SOURCE.uri)
    assert [(each.id, each.score) for each in document.segments] == [(unrated, 2.0)]

    # And it has the log of the old one
    entries = await records.feedback_at([SOURCE.uri], limit=5)
    assert [(entry.record_id, entry.reason) for entry in entries] == [
        (new, None),
        (new, "right"),
    ]

    # And its score, on which the next rating builds
    shown = await show(records, new)
    assert (shown.score, shown.ratings) == (given.score, given.ratings)
    assert (await rate(records, new, 0)).ratings == given.ratings + 1


async def test_a_rating_that_arrives_just_before_is_not_lost(
    records: RecordStore,
) -> None:
    # Given a source that was looked up before someone rates its segment
    [old] = (await store_source(records, draft("one"))).segment_ids
    found = await records.find_source(SOURCE)
    score = await rate(records, old, 4)

    # When the source is replaced
    source = draft("one", takes_over={"one": old})
    saved = await records.replace_source(source, replacing=found.revision)

    # Then the new segment has the rating
    [new] = await find_all(records)
    assert [new.id] == saved.segment_ids
    assert new.score == score.score


async def test_feedback_that_belongs_to_another_source_stays_there(
    records: RecordStore,
) -> None:
    # Given a rated segment that another source has taken over after it was looked up
    [moved] = (await store_source(records, draft("one"))).segment_ids
    await rate(records, moved, 4, reason="right")
    other = await save_parent(records, "file:///other")
    await save_record(records, "file:///a#one", parent_id=other)

    # When its old source is replaced, and the new version would take it over too
    source = draft("new", takes_over={"new": moved})
    [new] = (await store_source(records, source)).segment_ids

    # Then the feedback is still on the record of the other source
    [entry] = await records.feedback_at([SOURCE.uri, "file:///other"], limit=5)
    assert entry.record_id == moved
    assert (await rate(records, new, 1)).ratings == 1


# --- The text that was sent in ---


async def test_a_source_that_was_read_ends_the_text_that_was_sent_in(
    records: RecordStore,
) -> None:
    # Given a source whose text was sent in
    await store_source(records, draft("one"))
    await keep_text(records, SOURCE.uri, SOURCE.plugin, "one")

    # When a version that was read replaces it, then the sent text is gone
    await store_source(records, draft("two"))
    assert await records.sent_texts_at(SOURCE.uri) == {}
