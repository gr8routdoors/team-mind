"""Finds what is stored of a source: every version of it, with the segments."""

import json
import sqlite3

from team_mind_mcp.storage.records import (
    RecordKey,
    Revision,
    StoredSegment,
    StoredSource,
    StoredVersion,
)
from team_mind_mcp.storage.sqlite.documents import find_versions, read_metadata


def find(connection: sqlite3.Connection, key: RecordKey) -> StoredSource:
    """Tell what is stored under a key, which may be nothing."""
    versions = [
        version
        for version in find_versions(connection, key.uri, key.plugin)
        if version.record_type == key.record_type
    ]
    return StoredSource(
        revision=_revision_of(versions),
        versions=versions,
        segments=[
            segment
            for version in versions
            for segment in _read_segments(connection, version.id)
        ],
    )


def _revision_of(versions: list[StoredVersion]) -> Revision:
    """Sum the versions up. Each has an id that no other document ever gets."""
    parts = [
        (version.id, version.content_hash, version.plugin_version)
        for version in versions
    ]
    return Revision(json.dumps(parts))


def _read_segments(
    connection: sqlite3.Connection, document_id: int
) -> list[StoredSegment]:
    """Read the segments of a document in order, hidden ones included."""
    rows = connection.execute(
        "SELECT d.id, d.record_type, d.metadata FROM documents d "
        "JOIN doc_weights w ON w.doc_id = d.id "
        "WHERE d.parent_id = ? ORDER BY d.id",
        (document_id,),
    )
    return [
        StoredSegment(
            id=segment_id, record_type=record_type, metadata=read_metadata(metadata)
        )
        for segment_id, record_type, metadata in rows
    ]
