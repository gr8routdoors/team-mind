"""Tests for putting a source in place of its old version, as one step."""

from functools import partial

import pytest
from stored import (
    ANY_VECTOR,
    NOTHING,
    count_parts,
    find_uris,
    hide,
    keep_text,
    rate,
    read_record,
    read_records,
    read_vector,
    read_weight,
    run_sql,
    save_copy,
    save_parent,
    save_record,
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
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore

SOURCE = RecordKey("file:///a", "notes", "document")


def draft(
    *texts: str, key: RecordKey = SOURCE, takes_over: dict[str, int] | None = None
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
                    starting_score=0.5,
                    half_life_days=30,
                ),
                takes_over=old_ids.get(text),
            )
            for text in texts
        ],
    )


async def store(records: RecordStore, source: SourceDraft) -> SavedSource:
    """Put a source in place of whatever is stored under its key."""
    old = await records.find_source(source.document.key)
    return await records.replace_source(source, replacing=old.revision)


# --- Finding what is stored ---


async def test_a_source_is_found_with_all_of_its_segments(
    records: RecordStore,
) -> None:
    # Given a source with a hidden segment, and another plugin's source at its URI
    saved = await store(records, draft("one", "two"))
    one, two = saved.segment_ids
    await hide(records, one)
    await store(records, draft("three", key=RecordKey(SOURCE.uri, "other", "document")))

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
    records: SqliteRecordStore,
) -> None:
    # Given a stored source
    old = await store(records, draft("one", "two"))

    # When a new version replaces it
    new = await store(records, draft("two", "three"))

    # Then nothing is left of the old one
    for old_id in [old.document_id, *old.segment_ids]:
        assert count_parts(records, old_id) == NOTHING

    # And the new one is stored with its segments, which a search finds
    document, *segments = read_records(records)
    assert (document.id, document.metadata) == (new.document_id, {"title": "two"})
    assert [segment.id for segment in segments] == new.segment_ids
    for segment in segments:
        assert segment.parent_id == new.document_id
        assert read_weight(records, segment.id).usage_score == 0.5
        assert read_weight(records, segment.id).decay_half_life_days == 30
    assert set(await find_uris(records)) == {"file:///a#two", "file:///a#three"}


async def test_an_old_version_stays_if_the_new_one_cannot_be_stored(
    records: SqliteRecordStore,
) -> None:
    # Given a stored source, and a new version whose last segment is no JSON
    await store(records, draft("one", "two"))
    before = read_records(records)
    new = draft("one", "three")
    new.segments[-1].record.metadata["text"] = object()

    # When it is to replace the old one, then that fails
    with pytest.raises(TypeError, match="not JSON serializable"):
        await store(records, new)

    # And the old one is as it was
    assert read_records(records) == before
    assert set(await find_uris(records)) == {"file:///a#one", "file:///a#two"}


async def test_every_version_in_an_older_file_is_replaced(
    records: SqliteRecordStore,
) -> None:
    # Given a file in which a source was stored twice, and once as a plain record
    oldest = await save_parent(records, SOURCE.uri)
    await save_record(records, "a#1", parent_id=oldest)
    await save_record(records, "a#2", parent_id=save_copy(records, oldest))
    plain = await save_record(records, "plain", record_type=SOURCE.record_type)
    run_sql(records, "UPDATE documents SET uri = ? WHERE id = ?", SOURCE.uri, plain)

    # When it is stored again, then only the new version is left
    new = await store(records, draft("one"))
    assert [record.id for record in read_records(records)] == [
        new.document_id,
        *new.segment_ids,
    ]


async def test_a_segment_takes_over_a_record_of_another_document(
    records: SqliteRecordStore,
) -> None:
    # Given a rated record of another document, with the URI of a segment. An older
    # file can hold a second one.
    other = await save_parent(records)
    moved = await save_record(
        records, "file:///a#one", near=vector(1.0), parent_id=other
    )
    save_copy(records, moved)
    await rate(records, moved, 4)

    # When the source with that segment is stored
    saved = await store(records, draft("one"))

    # Then the older record belongs to it, with the new content
    assert saved.segment_ids == [moved]
    record = read_record(records, moved)
    assert (record.parent_id, record.metadata) == (saved.document_id, {"text": "one"})
    assert read_vector(records, moved) == ANY_VECTOR

    # And it keeps its rating, which now fades as the source says
    weight = read_weight(records, moved)
    assert (weight.signal_count, weight.decay_half_life_days) == (1, 30)


def test_two_segments_with_the_same_key_are_refused() -> None:
    message = "2 segments of type 'note' have the same URI 'file:///a#one'"

    with pytest.raises(ValueError, match=message):
        draft("one", "two", "one")


# --- Another program stores it too ---


async def test_a_source_that_has_changed_meanwhile_is_left_alone(
    records: SqliteRecordStore,
) -> None:
    # Given what was found before anything was stored, and after that
    before = await records.find_source(SOURCE)
    await store(records, draft("one"))
    first = await records.find_source(SOURCE)

    # When the same text is stored once more, which makes it another version
    await store(records, draft("one"))
    stored = read_records(records)

    # Then neither of the two can be replaced any more
    for outdated in (before, first):
        with pytest.raises(SourceChangedError):
            await records.replace_source(draft("two"), replacing=outdated.revision)
    assert read_records(records) == stored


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
    await store(records, draft("one"))
    found = await records.find_source(SOURCE)

    # When another type, another plugin and another URI get something
    await save_record(records, SOURCE.uri, record_type="summary")
    await save_record(records, SOURCE.uri, plugin="other", record_type="document")
    await save_record(records, "file:///b", record_type="document")

    # Then it can still be replaced
    await records.replace_source(draft("two"), replacing=found.revision)


# --- The feedback on its segments ---


async def test_a_segment_takes_over_the_feedback_on_the_old_one(
    records: SqliteRecordStore,
) -> None:
    # Given a source of which the second segment is rated and hidden
    old = await store(records, draft("one", "two"))
    rated = old.segment_ids[1]
    await rate(records, rated, 4, reason="right")
    await hide(records, rated)
    given = read_weight(records, rated)

    # When a new version takes that segment over under another name
    source = draft("new", "one", takes_over={"new": rated, "one": old.segment_ids[0]})
    new, unrated = (await store(records, source)).segment_ids

    # Then the new segment has the score, the count, the mark and the time of it
    taken_over = read_weight(records, new)
    assert taken_over.usage_score == given.usage_score
    assert taken_over.signal_count == given.signal_count
    assert taken_over.tombstoned
    assert taken_over.last_accessed == given.last_accessed

    # And its log, and the next rating builds on it
    entries = await records.feedback_at([SOURCE.uri], limit=5)
    assert [(entry.record_id, entry.reason) for entry in entries] == [
        (new, None),
        (new, "right"),
    ]
    assert (await rate(records, new, 0)).ratings == given.signal_count + 1

    # And the one that nobody rated starts with its own score
    assert read_weight(records, unrated).usage_score == 0.5
    assert read_weight(records, unrated).last_accessed is None


async def test_a_rating_that_arrives_just_before_is_not_lost(
    records: SqliteRecordStore,
) -> None:
    # Given a source that was looked up before someone rates its segment
    [old] = (await store(records, draft("one"))).segment_ids
    found = await records.find_source(SOURCE)
    score = await rate(records, old, 4)

    # When the source is replaced
    source = draft("one", takes_over={"one": old})
    saved = await records.replace_source(source, replacing=found.revision)

    # Then the new segment has the rating
    [new] = saved.segment_ids
    assert read_weight(records, new).usage_score == score.score


async def test_feedback_that_belongs_to_another_source_stays_there(
    records: SqliteRecordStore,
) -> None:
    # Given a rated segment that another source has taken over after it was looked up
    [moved] = (await store(records, draft("one"))).segment_ids
    await rate(records, moved, 4, reason="right")
    other = RecordKey("file:///other", "notes", "document")
    run_sql(
        records,
        "UPDATE documents SET parent_id = ? WHERE id = ?",
        await save_parent(records, other.uri),
        moved,
    )

    # When its old source is replaced, and the new version would take it over too
    source = draft("new", takes_over={"new": moved})
    [new] = (await store(records, source)).segment_ids

    # Then the feedback is still on the record of the other source
    assert read_weight(records, new).signal_count == 0
    [entry] = await records.feedback_at([SOURCE.uri, other.uri], limit=5)
    assert entry.record_id == moved


async def test_feedback_from_before_ratings_were_counted_is_taken_over(
    records: SqliteRecordStore,
) -> None:
    # Given a rating by an older version, which didn't store the number of ratings
    [rated] = (await store(records, draft("one"))).segment_ids
    score = await rate(records, rated, 4)
    run_sql(records, "UPDATE doc_weights SET signal_count = 0")

    # When the source is replaced, then the rating is still there
    source = draft("one", takes_over={"one": rated})
    [new] = (await store(records, source)).segment_ids
    assert read_weight(records, new).usage_score == score.score


# --- The text that was sent in ---


async def test_a_source_that_was_read_ends_the_text_that_was_sent_in(
    records: RecordStore,
) -> None:
    # Given a source whose text was sent in
    await store(records, draft("one"))
    await keep_text(records, SOURCE.uri, SOURCE.plugin, "one")

    # When a version that was read replaces it, then the sent text is gone
    await store(records, draft("two"))
    assert await records.sent_texts_at(SOURCE.uri) == {}
