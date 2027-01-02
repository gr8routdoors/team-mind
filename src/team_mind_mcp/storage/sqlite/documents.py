"""Reads documents and records back, with their segments."""

import json
import sqlite3

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.storage.records import (
    SENT_TEXT,
    Document,
    RecordId,
    RecordKey,
    RecordType,
    Segment,
    StoredRecord,
    StoredVersion,
)


def read_metadata(text: str | None) -> JsonObject:
    """What a row holds as its metadata, which is nothing in some rows."""
    return json.loads(text) if text else {}


def find_versions(
    connection: sqlite3.Connection, uri: str, plugin: str
) -> list[StoredVersion]:
    """Tell which versions of a source a plugin stored under a URI, oldest first."""
    # Left to itself, SQLite reads every row of the plugin.
    rows = connection.execute(
        "SELECT id, record_type, content_hash, plugin_version "
        "FROM documents INDEXED BY idx_documents_uri_plugin_record_type "
        "WHERE uri = ? AND plugin = ? ORDER BY id",
        (uri, plugin),
    )
    return [
        StoredVersion(
            id=doc_id,
            record_type=record_type,
            content_hash=content_hash,
            plugin_version=plugin_version,
        )
        for doc_id, record_type, content_hash, plugin_version in rows
    ]


def find_versions_of(
    connection: sqlite3.Connection, key: RecordKey
) -> list[StoredVersion]:
    """Tell what is stored under a key, oldest first. Older files can hold several."""
    return [
        version
        for version in find_versions(connection, key.uri, key.plugin)
        if version.record_type == key.record_type
    ]


def is_whole(connection: sqlite3.Connection, doc_id: RecordId) -> bool:
    """Tell whether a document that is there is no segment of another one."""
    found = connection.execute(
        "SELECT 1 FROM documents WHERE id = ? AND parent_id IS NULL", (doc_id,)
    )
    return found.fetchone() is not None


def read_whole(connection: sqlite3.Connection, uri: str) -> list[Document]:
    """Read the whole documents under a URI, oldest first.

    A segment's URI finds the document that the segment belongs to. A hidden document
    is read too, but without its hidden segments.
    """
    rows = connection.execute(
        """
        SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata,
               COALESCE(w.tombstoned, 0)
        FROM documents d
        LEFT JOIN doc_weights w ON d.id = w.doc_id
        WHERE d.id IN (SELECT COALESCE(parent_id, id) FROM documents WHERE uri = ?)
        ORDER BY d.id
        """,
        (uri,),
    ).fetchall()
    return [_read_document(connection, *row) for row in rows]


def _read_document(
    connection: sqlite3.Connection,
    doc_id: int,
    uri: str,
    plugin: str,
    record_type: str,
    metadata_text: str | None,
    is_hidden: int,
) -> Document:
    """Put a document together from its row and its segments."""
    metadata = read_metadata(metadata_text)
    sent_text = metadata.pop(SENT_TEXT, None)
    return Document(
        id=doc_id,
        uri=uri,
        plugin=plugin,
        record_type=record_type,
        metadata=metadata,
        sent_text=sent_text if isinstance(sent_text, str) else None,
        is_hidden=bool(is_hidden),
        segments=_read_segments(connection, doc_id),
    )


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
        Segment(
            id=doc_id,
            uri=uri,
            record_type=record_type,
            metadata=read_metadata(metadata),
            score=score,
        )
        for doc_id, uri, record_type, metadata, score in rows
    ]


def read_records_after(
    connection: sqlite3.Connection, record_type: RecordType, after_id: int, limit: int
) -> list[StoredRecord]:
    """Read the next records of a type, by id.

    Documents that only hold their segments aren't among them.
    """
    rows = connection.execute(
        "SELECT d.id, d.metadata FROM documents d "
        "JOIN doc_weights w ON w.doc_id = d.id "
        "WHERE d.plugin = ? AND d.record_type = ? AND d.id > ? "
        "ORDER BY d.id LIMIT ?",
        (*record_type, after_id, limit),
    )
    return [
        StoredRecord(id=doc_id, metadata=read_metadata(metadata))
        for doc_id, metadata in rows
    ]


def find_metadata(connection: sqlite3.Connection, doc_id: int) -> JsonObject | None:
    """A document's metadata, or None if there is no such document."""
    found = connection.execute("SELECT metadata FROM documents WHERE id = ?", (doc_id,))
    for (metadata,) in found:
        return read_metadata(metadata)
    return None
