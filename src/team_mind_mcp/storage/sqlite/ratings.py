"""Rates and hides records, and keeps a log of it."""

import sqlite3

from team_mind_mcp.storage.records import (
    FeedbackLogEntry,
    RecordFeedback,
    SegmentFeedback,
)
from team_mind_mcp.storage.scoring import score_after, within_range
from team_mind_mcp.storage.sqlite.documents import read_metadata


def add(
    connection: sqlite3.Connection,
    doc_id: int,
    signal: int,
    *,
    tombstone: bool | None,
    reason: str | None,
) -> RecordFeedback:
    """Rate a record, hide it or show it again, and log that.

    A signal of 0 given together with ``tombstone`` is no rating: the record is
    hidden or shown again, and its score stays as it is.

    Raises:
        ValueError: There is no such record, or it only holds its segments.
    """
    before = connection.execute(
        "SELECT usage_score, signal_count FROM doc_weights WHERE doc_id = ?", (doc_id,)
    ).fetchone()
    if before is None:
        raise ValueError(f"No weight entry for doc_id={doc_id}")

    score, ratings = before
    if signal == 0 and tombstone is not None:
        score = within_range(score)
    else:
        score = score_after(signal, score, ratings)
        ratings += 1
    hidden, last_accessed = connection.execute(
        "UPDATE doc_weights SET usage_score = ?, signal_count = ?, "
        "tombstoned = COALESCE(?, tombstoned), last_accessed = datetime('now') "
        "WHERE doc_id = ? RETURNING tombstoned, last_accessed",
        (score, ratings, tombstone, doc_id),
    ).fetchone()
    _log(connection, doc_id, signal, tombstone=tombstone, reason=reason)
    return {
        "doc_id": doc_id,
        "usage_score": score,
        "signal_count": ratings,
        "tombstoned": bool(hidden),
        "last_accessed": last_accessed,
    }


def _log(
    connection: sqlite3.Connection,
    doc_id: int,
    signal: int,
    *,
    tombstone: bool | None,
    reason: str | None,
) -> None:
    """Keep one feedback call, under the URI of the whole document.

    The URI of a segment can change with every edit of its document.
    """
    connection.execute(
        """
        INSERT INTO feedback_log
            (doc_id, uri, plugin, record_type, signal, tombstone, reason)
        SELECT d.id, COALESCE(p.uri, d.uri), d.plugin, d.record_type, ?, ?, ?
        FROM documents d
        LEFT JOIN documents p ON p.id = d.parent_id
        WHERE d.id = ?
        """,
        (signal, tombstone, reason or None, doc_id),
    )


def read_log(
    connection: sqlite3.Connection, uris: list[str], limit: int
) -> list[FeedbackLogEntry]:
    """List the feedback under URIs of documents, or of segments that they have now."""
    places = ", ".join("?" for _ in uris)
    rows = connection.execute(
        f"""
        SELECT doc_id, uri, plugin, record_type, signal, tombstone, reason, created_at
        FROM feedback_log
        WHERE uri IN ({places}) OR uri IN (
            SELECT p.uri
            FROM documents d
            JOIN documents p ON p.id = d.parent_id
            WHERE d.uri IN ({places})
        )
        ORDER BY id DESC
        LIMIT ?
        """,
        (*uris, *uris, limit),
    )
    return [
        {
            "doc_id": doc_id,
            "uri": uri,
            "plugin": plugin,
            "record_type": record_type,
            "signal": signal,
            "tombstone": None if tombstone is None else bool(tombstone),
            "reason": reason,
            "created_at": created_at,
        }
        for (
            doc_id,
            uri,
            plugin,
            record_type,
            signal,
            tombstone,
            reason,
            created_at,
        ) in rows
    ]


def read_of_segments(
    connection: sqlite3.Connection, uri: str, plugin: str, record_type: str
) -> list[SegmentFeedback]:
    """List a document's segments in order with their feedback, hidden ones included."""
    rows = connection.execute(
        """
        SELECT s.id, s.metadata, w.usage_score, w.signal_count, w.tombstoned,
               w.last_accessed
        FROM documents s
        JOIN documents p ON s.parent_id = p.id
        JOIN doc_weights w ON w.doc_id = s.id
        WHERE p.uri = ? AND p.plugin = ? AND p.record_type = ?
        ORDER BY s.id
        """,
        (uri, plugin, record_type),
    )
    return [
        {
            "metadata": read_metadata(metadata),
            "feedback": {
                "doc_id": segment_id,
                "usage_score": score,
                "signal_count": ratings,
                "tombstoned": bool(hidden),
                "last_accessed": last_accessed,
            }
            # Older versions stored ratings without counting them.
            if last_accessed
            else None,
        }
        for segment_id, metadata, score, ratings, hidden, last_accessed in rows
    ]


def hand_over(
    connection: sqlite3.Connection, doc_id: int, feedback: RecordFeedback
) -> None:
    """Give a record the feedback on an earlier one, with its entries in the log.

    Raises:
        ValueError: There is no such record, or it only holds its segments.
    """
    changed = connection.execute(
        """
        UPDATE doc_weights
        SET usage_score = :usage_score, signal_count = :signal_count,
            tombstoned = :tombstoned, last_accessed = :last_accessed
        WHERE doc_id = :doc_id
        """,
        {**feedback, "doc_id": doc_id},
    )
    if not changed.rowcount:
        raise ValueError(f"No weight entry for doc_id={doc_id}")
    connection.execute(
        """
        UPDATE feedback_log
        SET (doc_id, uri) = (
            SELECT d.id, COALESCE(p.uri, d.uri)
            FROM documents d
            LEFT JOIN documents p ON p.id = d.parent_id
            WHERE d.id = ?
        )
        WHERE doc_id = ?
        """,
        (doc_id, feedback["doc_id"]),
    )
