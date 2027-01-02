"""Rates and hides records, and keeps a log of it."""

import sqlite3
from typing import NamedTuple

from team_mind_mcp.storage.errors import RecordNotFoundError
from team_mind_mcp.storage.records import (
    Feedback,
    FeedbackEntry,
    RecordScore,
)
from team_mind_mcp.storage.scoring import score_after


class RecordFeedback(NamedTuple):
    """What all the feedback on a record came to, for the one that replaces it."""

    record_id: int
    score: float
    ratings: int
    is_hidden: int
    last_feedback_at: str


def add(
    connection: sqlite3.Connection, record_id: int, feedback: Feedback
) -> RecordScore:
    """Rate a record, hide it or show it again, and log that.

    Raises:
        RecordNotFoundError: There is no such record, or it only holds its segments.
    """
    before = connection.execute(
        "SELECT usage_score, signal_count FROM doc_weights WHERE doc_id = ?",
        (record_id,),
    ).fetchone()
    if before is None:
        raise RecordNotFoundError(f"No weight entry for doc_id={record_id}")

    earlier_score, earlier_ratings = before
    score, ratings = score_after(feedback, earlier_score, earlier_ratings)
    hidden, last_feedback_at = connection.execute(
        "UPDATE doc_weights SET usage_score = ?, signal_count = ?, "
        "tombstoned = COALESCE(?, tombstoned), last_accessed = datetime('now') "
        "WHERE doc_id = ? RETURNING tombstoned, last_accessed",
        (score, ratings, feedback.hidden, record_id),
    ).fetchone()
    _log(connection, record_id, feedback)
    return RecordScore(
        score=score,
        ratings=ratings,
        hidden=bool(hidden),
        last_feedback_at=last_feedback_at,
    )


def _log(connection: sqlite3.Connection, record_id: int, feedback: Feedback) -> None:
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
        (feedback.signal, feedback.hidden, feedback.reason or None, record_id),
    )


def read_log(
    connection: sqlite3.Connection, uris: list[str], limit: int
) -> list[FeedbackEntry]:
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
        FeedbackEntry(
            record_id=doc_id,
            uri=uri,
            plugin=plugin,
            record_type=record_type,
            signal=signal,
            hidden=None if tombstone is None else bool(tombstone),
            reason=reason,
            created_at=created_at,
        )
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


def read(connection: sqlite3.Connection, record_id: int) -> RecordFeedback | None:
    """What all the feedback on a record came to, or None if it never had any."""
    found = connection.execute(
        "SELECT usage_score, signal_count, tombstoned, last_accessed FROM doc_weights "
        # Older versions stored ratings without counting them.
        "WHERE doc_id = ? AND last_accessed IS NOT NULL",
        (record_id,),
    ).fetchone()
    return None if found is None else RecordFeedback(record_id, *found)


def hand_over(
    connection: sqlite3.Connection, doc_id: int, feedback: RecordFeedback
) -> None:
    """Give a record the feedback on an earlier one, with its entries in the log.

    Raises:
        RecordNotFoundError: There is no such record, or it only holds its segments.
    """
    changed = connection.execute(
        """
        UPDATE doc_weights
        SET usage_score = ?, signal_count = ?, tombstoned = ?, last_accessed = ?
        WHERE doc_id = ?
        """,
        (
            feedback.score,
            feedback.ratings,
            feedback.is_hidden,
            feedback.last_feedback_at,
            doc_id,
        ),
    )
    if not changed.rowcount:
        raise RecordNotFoundError(f"No weight entry for doc_id={doc_id}")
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
        (doc_id, feedback.record_id),
    )
