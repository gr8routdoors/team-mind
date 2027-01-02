"""Turns SQLite's errors into those that any store raises."""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager

from team_mind_mcp.storage.errors import RecordTooLargeError, StorageError


@contextmanager
def as_storage_errors() -> Generator[None]:
    """Raise what SQLite raises inside the block as a :class:`StorageError`."""
    try:
        yield
    except sqlite3.DataError as error:
        # Python only raises this kind for what is too big for SQLite.
        raise RecordTooLargeError(str(error)) from error
    except (sqlite3.Error, OverflowError) as error:
        # The second is for a number that has more digits than SQLite can store.
        raise StorageError(str(error)) from error
