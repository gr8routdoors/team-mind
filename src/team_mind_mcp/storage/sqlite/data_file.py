"""The SQLite file with one tenant's records, which other programs may use too."""

import asyncio
import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager

from team_mind_mcp.storage.sqlite import setup
from team_mind_mcp.storage.sqlite.failures import as_storage_errors

# A program that waits to write looks every 0.1 seconds whether it can.
_SECONDS_BEFORE_A_PAUSE = 0.2
_SECONDS_OF_A_PAUSE = 0.12


class DataFile:
    """A tenant's file, with the connection to it while it is open."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._open_connection: sqlite3.Connection | None = None
        self._seconds_written = 0.0

    def open(self) -> None:
        """Open the file, and bring its tables up to date.

        Raises:
            RuntimeError: The extension for vectors can't be loaded.
            StorageError: SQLite can't open the file or update its tables.
        """
        with as_storage_errors():
            self._open_connection = setup.connect(self.path)
            try:
                setup.create_tables(self._open_connection)
            except Exception:
                self.close()
                raise

    def close(self) -> None:
        """Close the file, if it is open."""
        if self._open_connection:
            self._open_connection.close()
            self._open_connection = None

    @property
    def connection(self) -> sqlite3.Connection:
        """The connection to the open file.

        Raises:
            RuntimeError: It isn't open.
        """
        if self._open_connection is None:
            raise RuntimeError("Database not initialized")
        return self._open_connection

    @contextmanager
    def connected(self) -> Generator[sqlite3.Connection]:
        """Use the connection, for what is a single step by itself.

        Raises:
            StorageError: SQLite failed.
        """
        with as_storage_errors():
            yield self.connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        """Make the writes inside the block one step: all of them, or none.

        A step can't be part of another one.

        Don't ``await`` inside the block. Other work would run in the meantime,
        and its writes would become part of this step.

        Raises:
            StorageError: SQLite failed, so none of them were made.
        """
        with as_storage_errors(), self.connection as connection:
            # Taking the write lock at once makes another program's write wait its
            # turn, where a later upgrade of the lock could fail.
            connection.execute("BEGIN IMMEDIATE")
            started = time.monotonic()
            try:
                yield
            finally:
                self._seconds_written += time.monotonic() - started

    async def let_others_write(self) -> None:
        """Give other work a turn, after each source of what may be a large batch.

        Transactions that follow each other without a break would leave another
        program no moment to write, so this pauses once enough time went into them.
        """
        pause = self._seconds_written >= _SECONDS_BEFORE_A_PAUSE
        if pause:
            self._seconds_written = 0.0
        await asyncio.sleep(_SECONDS_OF_A_PAUSE if pause else 0)
