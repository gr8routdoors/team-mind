"""
What the store does with files from older versions of Team Mind.

Those can hold several records under one key, and lack what was added since. How their
tables are brought up to date is in ``test_storage_schema``.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

from looking_inside import (
    NOTHING,
    count_parts,
    open_file,
    read_records,
    read_weight,
    run_sql,
    save_copy,
)
from stored import rate, save_parent, save_record

from team_mind_mcp.storage import (
    DocumentDraft,
    RecordDraft,
    RecordKey,
    SegmentDraft,
    SourceDraft,
)
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore

PAGE = "file:///page.md"


async def store_page(
    records: SqliteRecordStore, *, takes_over: int | None = None
) -> list[int]:
    """Store a page with one segment in place of the old one. Returns its segments."""
    document = DocumentDraft(
        key=RecordKey(PAGE, "notes", "document"), metadata={}, content_hash=""
    )
    segment = RecordDraft(
        key=RecordKey(f"{PAGE}#1", "notes", "note"), metadata={}, content_hash=""
    )
    old = await records.find_source(document.key)
    saved = await records.replace_source(
        SourceDraft(document, [SegmentDraft(segment, takes_over)]),
        replacing=old.revision,
    )
    return saved.segment_ids


# --- Several records under one key ---


async def test_the_oldest_of_several_records_is_updated(
    records: SqliteRecordStore,
) -> None:
    # Given a file with two records under one key
    oldest = await save_record(records, metadata={"version": 1})
    copy = save_copy(records, oldest)

    # When a record is saved under that key
    saved = await save_record(records, metadata={"version": 2})

    # Then it takes the place of the first
    assert saved == oldest
    versions = {each.id: each.metadata["version"] for each in read_records(records)}
    assert versions == {oldest: 2, copy: 1}


async def test_deleting_what_was_stored_twice_deletes_both(
    records: SqliteRecordStore,
) -> None:
    # Given a file with two records under one key, and one under another
    record = await save_record(records, "note://1")
    copy = save_copy(records, record)
    other = await save_record(records, "note://2")

    # When the first key is deleted
    count = await records.delete(RecordKey("note://1", "notes", "note"))

    # Then nothing of either is left, and the other record stays
    assert count == 2
    assert [count_parts(records, each) for each in (record, copy)] == [NOTHING] * 2
    assert [stored.id for stored in read_records(records)] == [other]


async def test_every_version_of_a_source_is_replaced(
    records: SqliteRecordStore,
) -> None:
    # Given a file in which a source was stored twice, and once as a plain record
    oldest = await save_parent(records, PAGE)
    await save_record(records, "a#1", parent_id=oldest)
    await save_record(records, "a#2", parent_id=save_copy(records, oldest))
    plain = await save_record(records, "plain", record_type="document")
    run_sql(records, "UPDATE documents SET uri = ? WHERE id = ?", PAGE, plain)

    # When it is stored again, then only the new version is left
    new = await save_parent(records, PAGE)
    assert [record.id for record in read_records(records)] == [new]


async def test_a_segment_takes_over_the_oldest_of_several_records(
    records: SqliteRecordStore,
) -> None:
    # Given a file with two records of another document, with the URI of a segment
    other = await save_parent(records)
    oldest = await save_record(records, f"{PAGE}#1", parent_id=other)
    copy = save_copy(records, oldest)

    # When the source with that segment is stored
    [segment] = await store_page(records)

    # Then the oldest belongs to it, and the copy stays where it was
    assert segment == oldest
    parents = {record.id: record.parent_id for record in read_records(records)}
    assert parents[copy] == other
    assert parents[oldest] != other


# --- What is missing in them ---


async def test_feedback_from_before_ratings_were_counted_is_taken_over(
    records: SqliteRecordStore,
) -> None:
    # Given a rating by an older version, which didn't store the number of ratings
    [rated] = await store_page(records)
    score = await rate(records, rated, 4)
    run_sql(records, "UPDATE doc_weights SET signal_count = 0")

    # When the source is replaced, then the rating is still there
    [new] = await store_page(records, takes_over=rated)
    assert read_weight(records, new).usage_score == score.score


async def test_a_database_without_hashes_and_versions_gets_them(tmp_path: Path) -> None:
    """SPEC-005 / STORY-001 / AC-005: Migration Adds Columns to Existing DB"""
    # Given a database from before both columns, with a record
    database = tmp_path / "old.sqlite"
    with closing(sqlite3.connect(database)) as old, old:
        old.execute("""
            CREATE TABLE documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uri TEXT NOT NULL,
                plugin TEXT NOT NULL DEFAULT '',
                doctype TEXT NOT NULL DEFAULT '',
                metadata JSON
            )
        """)
        old.execute(
            "INSERT INTO documents (uri, plugin, doctype) "
            "VALUES ('note://1', 'notes', 'note')"
        )

    # When it is opened and a record with both is saved
    with open_file(str(database)) as records:
        await save_record(
            records, record_type="summary", content_hash="h1", plugin_version="1.0.0"
        )
        old, new = await records.versions_at("note://1", "notes")

    # Then that one has them, and the old one has none yet
    assert (new.content_hash, new.plugin_version) == ("h1", "1.0.0")
    assert (old.content_hash, old.plugin_version) == (None, "0.0.0")
