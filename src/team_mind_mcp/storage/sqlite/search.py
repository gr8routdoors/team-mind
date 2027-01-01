"""Finds records by meaning or by their score, and ranks them."""

import re
import sqlite3
from collections.abc import Sequence

from team_mind_mcp.storage.records import SearchFilters, SimilarityHit, WeightHit
from team_mind_mcp.storage.scoring import SCORE_INFLUENCE
from team_mind_mcp.storage.sqlite import vectors
from team_mind_mcp.storage.sqlite.documents import read_metadata

# How many of the nearest records are ranked for each one returned, so that
# a score can lift a record over nearer ones.
_RANKED_FOR_EACH_RESULT = 4

_FIELD_NAME = re.compile(r"[A-Za-z0-9_]+")

# What is left of a score, from 1 at first to 1/2 after the half-life. A score without
# a half-life doesn't fade.
_LEFT_OF_SCORE = """
    CASE WHEN w.decay_half_life_days > 0
    THEN POWER(
        0.5,
        (JULIANDAY('now') - JULIANDAY(COALESCE(w.created_at, datetime('now'))))
        / w.decay_half_life_days
    )
    ELSE 1.0 END
"""


def find_nearest(
    connection: sqlite3.Connection,
    vector: Sequence[float],
    limit: int,
    filters: SearchFilters,
) -> list[SimilarityHit]:
    """Find the records nearest to a vector, and rank them by their score as well.

    The nearest ones that pass the filters are found first, a few times as many as
    asked for. Each then ranks by its distance, less a part of its score. A record
    without a weight counts as one without a rating.

    Raises:
        ValueError: The limit is more than one search can find.
    """
    if limit > vectors.MOST_NEIGHBORS:
        raise ValueError(
            f"A search returns at most {vectors.MOST_NEIGHBORS} records, "
            f"so its limit can't be {limit}."
        )
    if filters.let_nothing_by:
        return []

    conditions, values = _conditions_for(filters)
    neighbors = min(limit * _RANKED_FOR_EACH_RESULT, vectors.MOST_NEIGHBORS)
    rows = connection.execute(
        f"""
        SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata, d.parent_id,
               COALESCE(w.usage_score, 0.0), v.distance,
               v.distance - COALESCE(w.usage_score, 0.0) * {SCORE_INFLUENCE}
                   * {_LEFT_OF_SCORE} AS final_rank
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
        ORDER BY final_rank ASC
        LIMIT ?
        """,
        (vectors.as_bytes(vector), neighbors, *values, limit),
    )
    return [
        {
            "id": doc_id,
            "uri": uri,
            "plugin": plugin,
            "record_type": record_type,
            "metadata": read_metadata(metadata),
            "score": distance,
            "usage_score": score,
            "final_rank": rank,
            "parent_id": parent_id,
        }
        for (
            doc_id,
            uri,
            plugin,
            record_type,
            metadata,
            parent_id,
            score,
            distance,
            rank,
        ) in rows
    ]


def find_best_rated(
    connection: sqlite3.Connection, limit: int, filters: SearchFilters
) -> list[WeightHit]:
    """Find the records with the best scores, by what is left of each.

    A document that only holds its segments has no score, so it isn't among them.
    """
    if filters.let_nothing_by:
        return []

    conditions, values = _conditions_for(filters)
    rows = connection.execute(
        f"""
        SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata, d.parent_id,
               w.usage_score,
               w.usage_score * {_LEFT_OF_SCORE} AS weight_rank
        FROM documents d
        JOIN doc_weights w ON d.id = w.doc_id
        WHERE {conditions}
        ORDER BY weight_rank DESC
        LIMIT ?
        """,
        (*values, limit),
    )
    return [
        {
            "id": doc_id,
            "uri": uri,
            "plugin": plugin,
            "record_type": record_type,
            "metadata": read_metadata(metadata),
            "usage_score": score,
            "weight_rank": rank,
            "parent_id": parent_id,
        }
        for (
            doc_id,
            uri,
            plugin,
            record_type,
            metadata,
            parent_id,
            score,
            rank,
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
