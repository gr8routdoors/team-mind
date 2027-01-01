"""The part of sqlite-vec that Team Mind uses. The package declares no types."""

from sqlite3 import Connection

def load(conn: Connection) -> None: ...
