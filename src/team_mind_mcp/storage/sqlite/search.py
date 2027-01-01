"""Finds records by a vector or by their score."""

import re
import sqlite3

from team_mind_mcp.storage.records import (
    NearRecord,
    RatedRecord,
    SearchFilters,
    Vector,
)
from team_mind_mcp.storage.sqlite import vectors
from team_mind_mcp.storage.sqlite.documents import read_metadata

_FIELD_NAME = re.compile(r"[A-Za-z0-9_]+")

# A record without a weight counts as one that was made just now.
_AGE_IN_DAYS = "(JULIANDAY('now') - JULIANDAY(COALESCE(w.created_at, datetime('now'))))"

# The formula of ``scoring.score_left``, for a ranking of more records than are read.
_SCORE_LEFT = f"""
    w.usage_score * CASE WHEN w.decay_half_life_days > 0
    THEN POWER(0.5, {_AGE_IN_DAYS} / w.decay_half_life_days)
    ELSE 1.0 END
"""


def find_nearest(
    connection: sqlite3.Connection, vector: Vector, limit: int, filters: SearchFilters
) -> list[NearRecord]:
    """Find the records that pass the filters and are nearest to a vector.

    A record without a weight counts as one without a rating.
    """
    if filters.let_nothing_by:
        return []

    conditions, values = _conditions_for(filters)
    rows = connection.execute(
        f"""
        SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata, d.parent_id,
               COALESCE(w.usage_score, 0.0), v.distance, {_AGE_IN_DAYS},
               w.decay_half_life_days
        FROM vec_documents v
        JOIN documents d ON v.id = d.id
        LEFT JOIN doc_weights w ON d.id = w.doc_id
        WHERE v.embedding MATCH ? AND k = ?
          AND v.id IN (
              SELECT d.id
              FROM documents d
              LEFT JOIN doc_weights w ON d.id = w.doc_id
              WHERE {conditions}
          )
        ORDER BY v.distance
        """,
        (vectors.as_bytes(vector), limit, *values),
    )
    return [
        NearRecord(
            id=doc_id,
            uri=uri,
            plugin=plugin,
            record_type=record_type,
            metadata=read_metadata(metadata),
            parent_id=parent_id,
            score=score,
            distance=distance,
            age_in_days=age_in_days,
            half_life_days=half_life_days,
        )
        for (
            doc_id,
            uri,
            plugin,
            record_type,
            metadata,
            parent_id,
            score,
            distance,
            age_in_days,
            half_life_days,
        ) in rows
    ]


def find_best_rated(
    connection: sqlite3.Connection, limit: int, filters: SearchFilters
) -> list[RatedRecord]:
    """Find the records with the best scores, by what time has left of each.

    A document that only holds its segments has no score, so it isn't among them.
    """
    if filters.let_nothing_by:
        return []

    conditions, values = _conditions_for(filters)
    rows = connection.execute(
        f"""
        SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata, d.parent_id,
               w.usage_score, {_SCORE_LEFT} AS score_left
        FROM documents d
        JOIN doc_weights w ON d.id = w.doc_id
        WHERE {conditions}
        ORDER BY score_left DESC
        LIMIT ?
        """,
        (*values, limit),
    )
    return [
        RatedRecord(
            id=doc_id,
            uri=uri,
            plugin=plugin,
            record_type=record_type,
            metadata=read_metadata(metadata),
            parent_id=parent_id,
            score=score,
            score_left=left,
        )
        for (
            doc_id,
            uri,
            plugin,
            record_type,
            metadata,
            parent_id,
            score,
            left,
        ) in rows
    ]


def _conditions_for(filters: SearchFilters) -> tuple[str, list[str | float]]:
    """The SQL condition for a record to pass, and its parameters.

    It is about a document ``d`` with its weight ``w``. Hidden records never pass.
    """
    conditions = ["COALESCE(w.tombstoned, 0) = 0"]
    values: list[str | float] = []
    for column, allowed in (
        ("d.plugin", filters.plugins),
        ("d.record_type", filters.record_types),
    ):
        if allowed is not None:
            conditions.append(f"{column} IN ({', '.join('?' for _ in allowed)})")
            values += allowed
    for name, value in (filters.metadata or {}).items():
        condition, its_values = _metadata_condition(name, value)
        conditions.append(condition)
        values += its_values
    return " AND ".join(conditions), values


def _metadata_condition(name: str, value: str | float) -> tuple[str, list[str | float]]:
    """The SQL condition for a metadata field to be a value, and its parameters.

    SQLite has no booleans and reads a list as text, so the type is compared too.

    Raises:
        ValueError: The name can't be used in a filter.
    """
    if not _FIELD_NAME.fullmatch(name):
        raise ValueError(
            f"Invalid metadata filter key {name!r}: "
            "only alphanumeric characters and underscores are allowed"
        )
    field_type = f"json_type(d.metadata, '$.{name}')"
    if isinstance(value, bool):
        return f"{field_type} = ?", ["true" if value else "false"]
    types = "('text')" if isinstance(value, str) else "('integer', 'real')"
    is_equal = f"json_extract(d.metadata, '$.{name}') = ?"
    return f"({field_type} IN {types} AND {is_equal})", [value]
