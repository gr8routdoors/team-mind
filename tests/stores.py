"""The stores that the tests in ``tests/core/storage`` run on.

Every store has to pass all of them, so they only use the interface. A new store gets
them by adding its own :class:`StoreUnderTest` to ``STORES``.
"""

from abc import ABC, abstractmethod
from pathlib import Path

from looking_inside import make_older

from team_mind_mcp.storage import RecordStore, Storage
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage


class StoreUnderTest(ABC):
    """What a test needs of a store besides its interface."""

    @abstractmethod
    def __init__(self, folder: Path) -> None:
        """Get ready with an empty folder, which not every store has a use for."""

    @abstractmethod
    def connect(self) -> Storage:
        """Another way to the same data, as another program has it. It isn't open."""

    @abstractmethod
    def make_older(self, records: RecordStore, record_id: int, *, days: int) -> None:
        """Make a record as old as if it had been saved this many days ago."""


class SqliteUnderTest(StoreUnderTest):
    """Keeps its files in the folder."""

    def __init__(self, folder: Path) -> None:
        self._folder = str(folder)

    def connect(self) -> Storage:
        return SqliteStorage(self._folder)

    def make_older(self, records: RecordStore, record_id: int, *, days: int) -> None:
        assert isinstance(records, SqliteRecordStore)
        make_older(records, record_id, days=days)


STORES: dict[str, type[StoreUnderTest]] = {"SQLite": SqliteUnderTest}
