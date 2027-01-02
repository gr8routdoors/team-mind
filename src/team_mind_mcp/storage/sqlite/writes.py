"""Adds, changes and deletes records. Each call belongs to the caller's transaction."""

import json
import sqlite3
from collections.abc import Iterable

from team_mind_mcp.storage.errors import RecordNotFoundError
from team_mind_mcp.storage.records import DocumentDraft, RecordDraft, RecordId


def add_document(
    connection: sqlite3.Connection,
    draft: DocumentDraft | RecordDraft,
    parent_id: RecordId | None = None,
) -> RecordId:
    """Add a document, without a vector or a weight, and return its id.

    Raises:
        RecordNotFoundError: The document that it should be a part of isn't there.
    """
    if parent_id is not None:
        _require(connection, parent_id)
    version = draft.plugin_version
    [doc_id] = connection.execute(
        "INSERT INTO documents (uri, plugin, record_type, metadata, content_hash, "
        "plugin_version, semantic_type, media_type, parent_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (
            draft.key.uri,
            draft.key.plugin,
            draft.key.record_type,
            json.dumps(draft.metadata),
            draft.content_hash,
            "0.0.0" if version is None else version,
            draft.semantic_type or "",
            draft.media_type or "",
            parent_id,
        ),
    ).fetchone()
    return doc_id


def add_weight(
    connection: sqlite3.Connection,
    doc_id: int,
    starting_score: float,
    half_life_days: float | None,
) -> None:
    """Give a document what its place in the ranking is worked out from."""
    connection.execute(
        "INSERT INTO doc_weights (doc_id, usage_score, decay_half_life_days) "
        "VALUES (?, ?, ?)",
        (doc_id, starting_score, half_life_days),
    )


def change_document(
    connection: sqlite3.Connection, doc_id: RecordId, record: RecordDraft
) -> None:
    """Replace a document's metadata and hash, and what else the record says.

    Its vector and its weight are not part of that.

    Raises:
        RecordNotFoundError: The document isn't there, or the one that it should be a
            part of.
        ValueError: It should be a part of itself.
    """
    if record.parent_id == doc_id:
        raise ValueError(f"Document id={doc_id} cannot be its own parent")
    _require(connection, doc_id)
    if record.parent_id is not None:
        _require(connection, record.parent_id)
    connection.execute(
        "UPDATE documents SET metadata = ?, "
        "content_hash = ?, "
        "plugin_version = COALESCE(?, plugin_version), "
        "semantic_type = COALESCE(?, semantic_type), "
        "media_type = COALESCE(?, media_type), "
        "parent_id = COALESCE(?, parent_id) "
        "WHERE id = ?",
        (
            json.dumps(record.metadata),
            record.content_hash,
            record.plugin_version,
            record.semantic_type,
            record.media_type,
            record.parent_id,
            doc_id,
        ),
    )


def change_half_life(
    connection: sqlite3.Connection, doc_id: int, days: float | None
) -> None:
    """Set how fast a score fades, if the document has one. None is for not at all."""
    connection.execute(
        "UPDATE doc_weights SET decay_half_life_days = ? WHERE doc_id = ?",
        (days, doc_id),
    )


def delete_documents(connection: sqlite3.Connection, doc_ids: Iterable[int]) -> int:
    """Delete documents with their segments, and return how many records that were."""
    id_rows = {
        id_row
        for doc_id in doc_ids
        for id_row in connection.execute(
            "SELECT id FROM documents WHERE id = ?1 OR parent_id = ?1", (doc_id,)
        )
    }
    connection.executemany("DELETE FROM doc_weights WHERE doc_id = ?", id_rows)
    connection.executemany("DELETE FROM vec_documents WHERE id = ?", id_rows)
    connection.executemany("DELETE FROM documents WHERE id = ?", id_rows)
    return len(id_rows)


def _require(connection: sqlite3.Connection, doc_id: int) -> None:
    """Make sure that a document is there.

    Raises:
        RecordNotFoundError: It isn't.
    """
    found = connection.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,))
    if found.fetchone() is None:
        raise RecordNotFoundError(f"No document with id={doc_id}")
