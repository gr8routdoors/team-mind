"""The part of sqlite-vec that Team Mind uses. The package has no type information."""

from sqlite3 import Connection

def load(conn: Connection) -> None: ...
