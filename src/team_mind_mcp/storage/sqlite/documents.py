"""Reads documents and records back, with their segments."""

import json
import sqlite3

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.storage.records import (
    DocumentWithSegments,
    ExistingDocument,
    Segment,
    StoredRecord,
)


def read_metadata(text: str | None) -> JsonObject:
    """What a row holds as its metadata, which is nothing in some rows."""
    return json.loads(text) if text else {}


def find_versions(
    connection: sqlite3.Connection, uri: str, plugin: str, record_type: str
) -> list[ExistingDocument]:
    """Tell which versions of a source are stored under a URI by a plugin, as a type."""
    rows = connection.execute(
        "SELECT id, content_hash, plugin_version FROM documents "
        "WHERE uri = ? AND plugin = ? AND record_type = ?",
        (uri, plugin, record_type),
    )
    return [
        {"id": doc_id, "content_hash": content_hash, "plugin_version": plugin_version}
        for doc_id, content_hash, plugin_version in rows
    ]


def find_roots(connection: sqlite3.Connection, uri: str) -> list[int]:
    """List the ids of the whole documents under a URI, oldest first.

    A segment's URI finds the document that the segment belongs to.
    """
    rows = connection.execute(
        "SELECT DISTINCT COALESCE(parent_id, id) AS root_id "
        "FROM documents WHERE uri = ? ORDER BY root_id",
        (uri,),
    )
    return [root_id for (root_id,) in rows]


def read_whole(connection: sqlite3.Connection, doc_id: int) -> DocumentWithSegments:
    """Read a whole document with its segments in order, without the hidden ones.

    Args:
        connection: The database.
        doc_id: The document, or one of its segments. The document is read even if
            it is hidden itself, and says so.

    Raises:
        ValueError: There is no such document.
    """
    root = connection.execute(
        """
        SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata,
               COALESCE(w.tombstoned, 0)
        FROM documents d
        LEFT JOIN doc_weights w ON d.id = w.doc_id
        WHERE d.id = (SELECT COALESCE(parent_id, id) FROM documents WHERE id = ?)
        """,
        (doc_id,),
    ).fetchone()
    if root is None:
        raise ValueError(f"No document with id={doc_id}")
    root_id, uri, plugin, record_type, metadata, is_hidden = root

    segments = _read_segments(connection, root_id)
    scores = [segment["usage_score"] for segment in segments]
    return {
        "parent": {
            "id": root_id,
            "uri": uri,
            "plugin": plugin,
            "record_type": record_type,
            "metadata": read_metadata(metadata),
            "aggregate_score": sum(scores) / len(scores) if scores else None,
            "segment_count": len(segments),
            "tombstoned": bool(is_hidden),
        },
        "segments": segments,
    }


def _read_segments(connection: sqlite3.Connection, parent_id: int) -> list[Segment]:
    """Read a document's segments in order, without the hidden ones."""
    rows = connection.execute(
        """
        SELECT d.id, d.uri, d.record_type, d.metadata, COALESCE(w.usage_score, 0.0)
        FROM documents d
        LEFT JOIN doc_weights w ON d.id = w.doc_id
        WHERE d.parent_id = ? AND COALESCE(w.tombstoned, 0) = 0
        ORDER BY d.id
        """,
        (parent_id,),
    )
    return [
        {
            "id": doc_id,
            "uri": uri,
            "record_type": record_type,
            "metadata": read_metadata(metadata),
            "usage_score": score,
        }
        for doc_id, uri, record_type, metadata, score in rows
    ]


def read_records_after(
    connection: sqlite3.Connection,
    plugin: str,
    record_type: str,
    after_id: int,
    limit: int,
) -> list[StoredRecord]:
    """Read the next records of a type, by id.

    Documents that only hold their segments aren't among them.
    """
    rows = connection.execute(
        "SELECT d.id, d.metadata FROM documents d "
        "JOIN doc_weights w ON w.doc_id = d.id "
        "WHERE d.plugin = ? AND d.record_type = ? AND d.id > ? "
        "ORDER BY d.id LIMIT ?",
        (plugin, record_type, after_id, limit),
    )
    return [
        {"id": doc_id, "metadata": read_metadata(metadata)} for doc_id, metadata in rows
    ]


def find_metadata(connection: sqlite3.Connection, doc_id: int) -> JsonObject | None:
    """A document's metadata, or None if there is no such document."""
    found = connection.execute("SELECT metadata FROM documents WHERE id = ?", (doc_id,))
    for (metadata,) in found:
        return read_metadata(metadata)
    return None
