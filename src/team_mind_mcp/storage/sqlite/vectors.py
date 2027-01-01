"""The vectors that a search by meaning compares, in a table of ``sqlite-vec``."""

import sqlite3
import struct
from collections import Counter
from collections.abc import Sequence

import sqlite_vec

from team_mind_mcp.embedding import VECTORS_VERSION

# The most records that sqlite-vec finds in one search.
MOST_NEIGHBORS = 4096


def load_extension(connection: sqlite3.Connection) -> None:
    """Teach a connection to compare vectors.

    Raises:
        RuntimeError: The extension can't be loaded.
    """
    allow = True  # A name, because Ruff wants one for a flag that is passed by place.
    connection.enable_load_extension(allow)
    try:
        sqlite_vec.load(connection)
    except Exception as error:
        raise RuntimeError(
            f"Missing dependency or failed to load sqlite-vec: {error}"
        ) from error


def create_table(connection: sqlite3.Connection) -> None:
    """Create the table for the vectors, unless it is there."""
    connection.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS vec_documents USING vec0(
            id INTEGER PRIMARY KEY,
            embedding float[768]
        )
    """)


def as_bytes(vector: Sequence[float]) -> bytes:
    """A vector in the form that the table takes."""
    return struct.pack(f"{len(vector)}f", *vector)


def put(connection: sqlite3.Connection, doc_id: int, vector: Sequence[float]) -> None:
    """Give a record a vector, in place of the one that it may have.

    It has none yet when its record type has only since named a text to search by.
    """
    has_vector = connection.execute(
        "SELECT 1 FROM vec_documents WHERE id = ?", (doc_id,)
    ).fetchone()
    if has_vector:
        connection.execute(
            "UPDATE vec_documents SET embedding = ? WHERE id = ?",
            (as_bytes(vector), doc_id),
        )
    else:
        connection.execute(
            "INSERT INTO vec_documents (id, embedding) VALUES (?, ?)",
            (doc_id, as_bytes(vector)),
        )


def remove(connection: sqlite3.Connection, doc_id: int) -> None:
    """Take a record's vector away, if it has one."""
    connection.execute("DELETE FROM vec_documents WHERE id = ?", (doc_id,))


def count(connection: sqlite3.Connection) -> Counter[str]:
    """Count the records that have a vector, by record type (``plugin:type``)."""
    return Counter(
        dict(
            connection.execute(
                "SELECT d.plugin || ':' || d.record_type, COUNT(*) "
                "FROM vec_documents v JOIN documents d ON d.id = v.id GROUP BY 1"
            )
        )
    )


def are_outdated(connection: sqlite3.Connection) -> bool:
    """Whether some vectors may be from an older version, which can't be searched.

    SQLite's ``user_version``, a number that each database file has for its
    program to use, holds the ``VECTORS_VERSION`` of the vectors.
    """
    [version] = connection.execute("PRAGMA user_version").fetchone()
    return version != VECTORS_VERSION


def mark_current(connection: sqlite3.Connection) -> None:
    """Note that every vector is of the current ``VECTORS_VERSION``."""
    connection.execute(f"PRAGMA user_version = {VECTORS_VERSION:d}")
