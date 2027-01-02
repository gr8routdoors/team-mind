"""What Team Mind asks of a store, whatever database is behind it."""

from abc import ABC, abstractmethod

from team_mind_mcp.storage.records import (
    NO_FILTERS,
    NearRecord,
    RatedRecord,
    SearchFilters,
    Vector,
)

# The most records that one search for the nearest ones has to find.
MOST_NEIGHBORS = 4096


class RecordStore(ABC):
    """The records of one tenant.

    Each call is awaited, and may let other work run.
    """

    # --- Searching ---

    @abstractmethod
    async def find_nearest(
        self, vector: Vector, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[NearRecord]:
        """Find the records nearest to a vector, nearest first.

        Hidden records and those without a vector are never among them. The filters
        don't leave a search short: if enough records pass them, ``limit`` of them are
        returned.

        Args:
            vector: What to be near to, with a length of 1 as the stored ones have.
            limit: How many records to find, up to ``MOST_NEIGHBORS``.
            filters: What the records have in common.

        Raises:
            ValueError: A metadata filter's name has something else in it than letters,
                digits and underscores.
        """

    @abstractmethod
    async def find_best_rated(
        self, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[RatedRecord]:
        """Find the records with the best scores, by what time has left of each.

        Hidden records are never among them, and neither are documents that only hold
        their segments, because those have no score.

        Args:
            limit: How many records to find.
            filters: What the records have in common.

        Raises:
            ValueError: A metadata filter's name has something else in it than letters,
                digits and underscores.
        """

    # --- Upkeep of the vectors ---

    @abstractmethod
    async def has_outdated_vectors(self) -> bool:
        """Whether vectors may be from an older version, which can't be searched."""
