"""
The tables and indexes of the SQLite store, and bringing older files up to date.

SPEC-001 / STORY-002: SQLite Embedded Storage Engine
SPEC-002 / STORY-002: Storage Schema Evolution
SPEC-004 / STORY-002: Doc Weights Table
SPEC-009 / STORY-002: Record Type Rename
SPEC-011 / STORY-001: Parent ID Schema and Index
"""

from pathlib import Path
from typing import NamedTuple

import pytest
from looking_inside import (
    Parts,
    StoredRecord,
    count_parts,
    open_file,
    read_records,
    read_weight,
    run_sql,
)
from stored import find_uris, rate, save_record

from team_mind_mcp.storage import SearchFilters
from team_mind_mcp.storage.sqlite.data_file import DataFile
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage


class Column(NamedTuple):
    """A column of a table, as SQLite describes it."""

    name: str
    type: str
    required: bool
    default: str | None


def read_columns(records: SqliteRecordStore, table: str) -> set[Column]:
    rows = run_sql(
        records,
        'SELECT name, type, "notnull", dflt_value FROM pragma_table_info(?)',
        table,
    )
    return {
        Column(name, type_, bool(required), default)
        for name, type_, required, default in rows
    }


def read_indexes(records: SqliteRecordStore) -> dict[str, list[str]]:
    """The columns of each index on the documents, by its name."""
    rows = run_sql(
        records,
        "SELECT i.name, c.name FROM pragma_index_list('documents') i "
        "JOIN pragma_index_info(i.name) c ORDER BY i.name, c.seqno",
    )
    indexes: dict[str, list[str]] = {}
    for index, column in rows:
        indexes.setdefault(index, []).append(column)
    return indexes


# --- A new database ---


def test_a_new_database_has_its_tables(records: SqliteRecordStore) -> None:
    """
    SPEC-001 / STORY-002 / AC-001: Database Initialization
    SPEC-002 / STORY-002 / AC-001: New Columns on Fresh Database
    SPEC-004 / STORY-002 / AC-001: Table Created on Initialize
    SPEC-009 / STORY-002 / AC-007: The Column Is Named record_type
    SPEC-011 / STORY-001 / AC-001: Parent Is Empty unless Given
    """
    # Given a new database
    # Then its documents have a required plugin and record type, and may have a parent
    assert read_columns(records, "documents") >= {
        Column("plugin", "TEXT", required=True, default="''"),
        Column("record_type", "TEXT", required=True, default="''"),
        Column("parent_id", "INTEGER", required=False, default=None),
    }

    # And there is a place for their weights and vectors
    assert {column.name for column in read_columns(records, "doc_weights")} >= {
        "doc_id",
        "usage_score",
        "last_accessed",
        "created_at",
        "tombstoned",
        "decay_half_life_days",
    }
    assert {column.name for column in read_columns(records, "vec_documents")} >= {
        "id",
        "embedding",
    }


def test_a_new_database_has_its_indexes(records: SqliteRecordStore) -> None:
    """
    SPEC-002 / STORY-002 / AC-002: Indexes Created
    SPEC-009 / STORY-002 / AC-002: New Indexes Created
    SPEC-011 / STORY-001 / AC-003: Index on the Parent
    """
    assert read_indexes(records) == {
        "idx_documents_plugin": ["plugin"],
        "idx_documents_record_type": ["record_type"],
        "idx_documents_plugin_record_type": ["plugin", "record_type"],
        "idx_documents_uri_plugin_record_type": ["uri", "plugin", "record_type"],
        "idx_documents_semantic_type": ["semantic_type"],
        "idx_documents_parent_id": ["parent_id"],
    }


# --- A database from an earlier version ---


@pytest.fixture
def old_records(tmp_path: Path) -> SqliteRecordStore:
    """Records whose file isn't there yet. SQL that runs on them makes an older one."""
    path = str(tmp_path / "old.sqlite")
    return SqliteRecordStore(path, lambda: DataFile(path))


@pytest.mark.parametrize(
    ("columns", "indexes", "stored"),
    [
        pytest.param([], {}, {}, id="before plugins"),
        pytest.param(
            ["plugin TEXT NOT NULL DEFAULT ''", "doctype TEXT NOT NULL DEFAULT ''"],
            {
                "idx_documents_doctype": "doctype",
                "idx_documents_plugin_doctype": "plugin, doctype",
                "idx_documents_uri_plugin_doctype": "uri, plugin, doctype",
            },
            {"plugin": "notes", "doctype": "note"},
            id="before the rename",
        ),
        pytest.param(
            [
                "plugin TEXT NOT NULL DEFAULT ''",
                "record_type TEXT NOT NULL DEFAULT ''",
                "content_hash TEXT",
                "plugin_version TEXT DEFAULT '0.0.0'",
                "semantic_type TEXT NOT NULL DEFAULT ''",
                "media_type TEXT NOT NULL DEFAULT ''",
            ],
            {},
            {"plugin": "notes", "record_type": "note"},
            id="before parents",
        ),
    ],
)
def test_an_older_database_is_brought_up_to_date(
    old_records: SqliteRecordStore,
    records: SqliteRecordStore,
    columns: list[str],
    indexes: dict[str, str],
    stored: dict[str, str],
) -> None:
    """
    SPEC-002 / STORY-002: Existing databases get the new columns
    SPEC-005 / STORY-001 / AC-006: and an index for looking up a source
    SPEC-004 / STORY-002 / AC-005: and a table for weights, without any in it
    SPEC-009 / STORY-002 / AC-001, AC-002, AC-007: doctype becomes record_type
    SPEC-011 / STORY-001 / AC-002: and no record has a parent
    """
    # Given a database with a record, from before there were weights
    first_columns = ["id INTEGER PRIMARY KEY AUTOINCREMENT", "uri TEXT NOT NULL"]
    definition = ", ".join([*first_columns, "metadata JSON", *columns])
    run_sql(old_records, f"CREATE TABLE documents ({definition})")
    for name, indexed in indexes.items():
        run_sql(old_records, f"CREATE INDEX {name} ON documents({indexed})")
    row = {"uri": "note://1", "metadata": '{"title": "A"}', **stored}
    run_sql(
        old_records,
        f"INSERT INTO documents ({', '.join(row)}) "
        f"VALUES ({', '.join('?' for _ in row)})",
        *row.values(),
    )

    # When it is opened, twice
    for _ in range(2):
        with open_file(old_records.path):
            pass

    # Then it has the same tables and indexes as a new one
    for table in ("documents", "doc_weights", "feedback_log"):
        assert read_columns(old_records, table) == read_columns(records, table)
    assert read_indexes(old_records) == read_indexes(records)

    # And the record is still there, without a weight
    plugin, record_type = stored.values() or ("", "")
    assert read_records(old_records) == [
        StoredRecord(
            id=1,
            uri="note://1",
            plugin=plugin,
            record_type=record_type,
            content_hash=None,
            plugin_version="0.0.0",
            semantic_type="",
            media_type="",
            parent_id=None,
            metadata={"title": "A"},
        )
    ]
    assert count_parts(old_records) == Parts(documents=1)


async def test_an_older_database_gets_a_log_and_a_count_of_ratings(
    storage: SqliteStorage, records: SqliteRecordStore
) -> None:
    # Given a database with a record, from before ratings were counted or logged
    record = await save_record(records, "note://1")
    await storage.close()
    run_sql(records, "DROP TABLE feedback_log")
    run_sql(records, "ALTER TABLE doc_weights DROP COLUMN signal_count")

    # When it is opened and the record is rated
    await storage.open()
    await rate(records, record, 3, reason="right")

    # Then the rating is counted, and its reason is kept
    assert read_weight(records, record).signal_count == 1
    [entry] = await records.feedback_at(["note://1"], limit=5)
    assert entry.reason == "right"


async def test_a_record_from_before_weights_counts_as_unrated(
    records: SqliteRecordStore,
) -> None:
    """SPEC-004 / STORY-002 / AC-005: Existing Databases Get Migration"""
    # Given a record without a weight, between a better and a worse one
    await save_record(records, "disliked", starting_score=-1.0)
    old = await save_record(records, "old")
    await save_record(records, "liked", starting_score=1.0)
    run_sql(records, "DELETE FROM doc_weights WHERE doc_id = ?", old)

    # When it is updated in place
    await save_record(records, "old", {"new": True})

    # Then it still has none
    assert count_parts(records, old) == Parts(documents=1, vectors=1)

    # And a search counts its score as 0, while a ranking by score leaves it out
    assert await find_uris(records) == ["liked", "old", "disliked"]
    ranked = await records.find_best_rated(limit=5)
    assert [record.uri for record in ranked] == ["liked", "disliked"]


async def test_a_record_whose_metadata_is_null_matches_no_filter(
    records: SqliteRecordStore,
) -> None:
    """SPEC-010 / STORY-004: NULL metadata is left out when there is a filter"""
    # Given a record with metadata, and one that has NULL there
    await save_record(records, "sad", {"mood": "sad"}, starting_score=1.0)
    bare = await save_record(records, "bare")
    run_sql(records, "UPDATE documents SET metadata = NULL WHERE id = ?", bare)

    # When everything is searched, then both are found
    by_score = await records.find_best_rated(limit=5)
    assert [record.metadata for record in by_score] == [{"mood": "sad"}, {}]
    assert await find_uris(records) == ["sad", "bare"]

    # When a field is asked for, then the bare one is left out
    sad = SearchFilters(metadata={"mood": "sad"})
    by_score = await records.find_best_rated(limit=5, filters=sad)
    assert [record.uri for record in by_score] == ["sad"]
    assert await find_uris(records, metadata=sad.metadata) == ["sad"]
