"""Looks at what the SQLite store keeps, and changes it behind the store's back.

Most tests run on SQLite, and use this to check what is stored. The tests in
``tests/core/storage`` don't, because every store has to pass them. The looking goes
through a connection of its own, so it only sees what was committed.
"""

import json
import sqlite3
import struct
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import Any, NamedTuple

import sqlite_vec
from stored import VECTOR_SIZE

from team_mind_mcp.storage.sqlite.data_file import DataFile
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore

# --- What is stored ---


@dataclass(frozen=True)
class StoredRecord:
    """A record as it is stored, without its vector and weight."""

    id: int
    uri: str
    plugin: str
    record_type: str
    content_hash: str | None
    plugin_version: str
    semantic_type: str
    media_type: str
    parent_id: int | None
    metadata: dict[str, Any]  # Empty if none was stored.


@dataclass(frozen=True)
class StoredWeight:
    """What a record's place in the ranking is worked out from."""

    usage_score: float
    signal_count: int
    tombstoned: bool
    decay_half_life_days: float | None
    created_at: str
    last_accessed: str | None


class Parts(NamedTuple):
    """How many of each part of a record are stored."""

    documents: int = 0
    vectors: int = 0
    weights: int = 0


NOTHING = Parts()
WHOLE_RECORD = Parts(documents=1, vectors=1, weights=1)


def read_records(
    records: SqliteRecordStore, record_type: str | None = None
) -> list[StoredRecord]:
    """Every stored record, or every one of a type, in the order they were saved."""
    rows = run_sql(
        records,
        "SELECT id, uri, plugin, record_type, content_hash, plugin_version, "
        "semantic_type, media_type, parent_id, metadata FROM documents ORDER BY id",
    )
    stored = [
        StoredRecord(*envelope, metadata=json.loads(metadata or "{}"))
        for *envelope, metadata in rows
    ]
    return [r for r in stored if record_type in (None, r.record_type)]


def read_record(records: SqliteRecordStore, doc_id: int) -> StoredRecord:
    """The record with this id, which has to be there."""
    [record] = [r for r in read_records(records) if r.id == doc_id]
    return record


def read_weight(records: SqliteRecordStore, doc_id: int) -> StoredWeight:
    """The weight of a record, which has to have one."""
    [(score, signals, tombstoned, *rest)] = run_sql(
        records,
        "SELECT usage_score, signal_count, tombstoned, decay_half_life_days, "
        "created_at, last_accessed FROM doc_weights WHERE doc_id = ?",
        doc_id,
    )
    return StoredWeight(score, signals, bool(tombstoned), *rest)


def read_vector(records: SqliteRecordStore, doc_id: int) -> list[float]:
    """The vector of a record, which has to have one.

    Compare it with ``pytest.approx``, since it is stored with fewer digits.
    """
    [[packed]] = run_sql(
        records, "SELECT embedding FROM vec_documents WHERE id = ?", doc_id
    )
    return list(struct.unpack(f"{VECTOR_SIZE}f", packed))


def count_parts(records: SqliteRecordStore, doc_id: int | None = None) -> Parts:
    """Count what is stored under an id, or in all.

    It also counts a vector or weight that was left behind by a deleted record.
    """
    counts = [
        run_sql(
            records,
            f"SELECT COUNT(*) FROM {table} WHERE ?1 IS NULL OR {key} = ?1",
            doc_id,
        )[0][0]
        for table, key in [
            ("documents", "id"),
            ("vec_documents", "id"),
            ("doc_weights", "doc_id"),
        ]
    ]
    return Parts(*counts)


# --- Changing it ---


def save_copy(records: SqliteRecordStore, record_id: int) -> int:
    """Store a record once more under the same key, and return the id of the copy.

    Only files from older versions have that. The copy belongs to the same document.
    """
    [[copy_id]] = run_sql(
        records,
        "INSERT INTO documents (uri, plugin, record_type, metadata, content_hash, "
        "plugin_version, semantic_type, media_type, parent_id) "
        "SELECT uri, plugin, record_type, metadata, content_hash, "
        "plugin_version, semantic_type, media_type, parent_id "
        "FROM documents WHERE id = ? RETURNING id",
        record_id,
    )
    run_sql(
        records,
        "INSERT INTO vec_documents (id, embedding) "
        "SELECT ?, embedding FROM vec_documents WHERE id = ?",
        copy_id,
        record_id,
    )
    run_sql(
        records,
        "INSERT INTO doc_weights (doc_id, usage_score, decay_half_life_days) "
        "SELECT ?, usage_score, decay_half_life_days "
        "FROM doc_weights WHERE doc_id = ?",
        copy_id,
        record_id,
    )
    return copy_id


def make_older(records: SqliteRecordStore, doc_id: int, *, days: int) -> None:
    """Make a record as old as if it had been saved this many days ago."""
    run_sql(
        records,
        "UPDATE doc_weights SET created_at = datetime(created_at, ?) WHERE doc_id = ?",
        f"-{days} days",
        doc_id,
    )


# --- The file itself ---


@contextmanager
def open_file(path: str) -> Generator[SqliteRecordStore]:
    """Open a data file that belongs to no tenant, such as one of an older version."""
    with closing(DataFile(path)) as file:
        file.open()
        yield SqliteRecordStore(path, lambda: file)


def run_sql(
    records: SqliteRecordStore, statement: str, *parameters: object
) -> list[tuple[Any, ...]]:
    """Run one SQL statement on the store's file, and return its rows.

    For what only one test needs; anything else has a helper above.
    """
    with closing(sqlite3.connect(records.path)) as database, database:
        allow = True  # It can't be given by name, which Ruff asks for.
        database.enable_load_extension(allow)
        sqlite_vec.load(database)
        return database.execute(statement, parameters).fetchall()


@contextmanager
def another_program_writing(records: SqliteRecordStore) -> Generator[None]:
    """Keep everyone else from writing to the database for a while."""
    with closing(sqlite3.connect(records.path)) as program:
        program.execute("BEGIN IMMEDIATE")
        yield
