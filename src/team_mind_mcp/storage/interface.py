"""What Team Mind asks of a store, whatever database is behind it."""

from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import AsyncIterator

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.storage.records import (
    NO_FILTERS,
    Document,
    Feedback,
    FeedbackEntry,
    NearRecord,
    PluginRecord,
    RatedRecord,
    RecordDraft,
    RecordKey,
    RecordScore,
    RecordType,
    Revision,
    SavedRecord,
    SavedSource,
    SearchFilters,
    SentText,
    SourceDraft,
    StoredRecord,
    StoredSource,
    StoredVersion,
    Tenant,
    Vector,
)

# The most records that one search for the nearest ones has to find.
MOST_NEIGHBORS = 4096


class RecordStore(ABC):
    """The records of one tenant.

    Each call is awaited, and may let other work run. Any of them raises a
    :class:`StorageError` if the database fails, and then has changed nothing. A write
    whose metadata holds something that JSON has no form for, such as a set, raises a
    :class:`TypeError` and changes nothing either.
    """

    # --- Saving and deleting ---

    @abstractmethod
    async def save(self, record: RecordDraft) -> SavedRecord:
        """Store a record, in place of the one with its key if there is one.

        A record that was there keeps its id, its score, its ratings and whether it is
        hidden. Its parent, plugin version, semantic type and media type stay too where
        the new one has None. None as the vector or half-life means that it has none.
        In a store that holds several records with the key, the oldest is replaced.

        Raises:
            RecordNotFoundError: There is no document with its ``parent_id``.
            ValueError: The record would be its own parent.
        """

    @abstractmethod
    async def find_source(self, key: RecordKey) -> StoredSource:
        """Tell what is stored under a key, which may be nothing."""

    @abstractmethod
    async def replace_source(
        self, source: SourceDraft, *, replacing: Revision
    ) -> SavedSource:
        """Put a document with its segments in place of everything under its key.

        That happens as a whole or not at all. A segment that takes over an old one
        gets the feedback on it: the score, the count of ratings, whether it is hidden,
        and its entries in the log. If the old one was never rated or hidden, the new
        one starts with its own score.

        Args:
            source: The document and its segments. A segment whose key is that of a
                record of another document takes that record over.
            replacing: What :meth:`find_source` told when the source was prepared.

        Raises:
            SourceChangedError: Something else has been stored or deleted under the key
                since then.
        """

    @abstractmethod
    async def delete(self, key: RecordKey, sent: SentText | None = None) -> int:
        """Delete everything that is stored under a key, with the segments of it.

        Args:
            key: What to delete.
            sent: What to keep with the plugin's other records under the URI. It only
                counts if the earlier text goes with what is deleted, or if that has a
                ``local_payload`` and so left the new text no place. A newer text
                that the store keeps for the plugin stays.

        Returns:
            How many records that were, segments included.
        """

    # --- Reading ---

    @abstractmethod
    async def versions_at(self, uri: str, plugin: str) -> list[StoredVersion]:
        """Tell which versions of a source a plugin stored under a URI, oldest first."""

    @abstractmethod
    async def documents_at(self, uri: str) -> list[Document]:
        """Read the whole documents that are stored under a URI, oldest first.

        A segment's URI finds the document that the segment belongs to. A hidden
        document is read too, and says so.
        """

    # --- Texts that were sent in ---

    @abstractmethod
    async def sent_texts_at(self, uri: str) -> dict[str, str]:
        """The texts that were sent in for a URI, by the plugin that has a copy.

        Plugins only have different ones if they were at work at different times.
        """

    @abstractmethod
    async def keep_sent_text(self, uri: str, plugin: str, sent: SentText) -> None:
        """Keep a text with what a plugin has stored under a URI already.

        Nothing changes if it has stored nothing there. A newer text that the store
        keeps for the plugin stays.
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

    # --- Feedback ---

    @abstractmethod
    async def add_feedback(self, record_id: int, feedback: Feedback) -> RecordScore:
        """Rate a record, hide it or show it again, and keep the call in the log.

        The new score is that of :func:`team_mind_mcp.storage.scoring.score_after`.

        Raises:
            RecordNotFoundError: There is no such record, or it only holds its segments.
        """

    @abstractmethod
    async def feedback_at(self, uris: list[str], *, limit: int) -> list[FeedbackEntry]:
        """List the feedback given on a document and its segments, newest first.

        Feedback on a record that has been removed since is listed too.

        Args:
            uris: The URI of a document, or of a segment that it has now, in each
                spelling that it may be stored under.
            limit: The most entries to return.
        """

    # --- Upkeep of the vectors ---

    @abstractmethod
    async def has_outdated_vectors(self) -> bool:
        """Whether vectors may be from an older version, which can't be searched."""

    @abstractmethod
    async def count_vectors(self) -> Counter[RecordType]:
        """Count the records that have a vector, by their type."""

    @abstractmethod
    def each_record(self, record_type: RecordType) -> AsyncIterator[StoredRecord]:
        """Go through the records of a type, in the order in which they were added.

        Documents that only hold their segments aren't among them. The store can be
        written to on the way.
        """

    @abstractmethod
    async def replace_vector(self, record: StoredRecord, vector: Vector) -> None:
        """Give a record a new vector, unless it has changed since it was read."""

    @abstractmethod
    async def mark_vectors_current(self) -> None:
        """Note that every vector is of the current version."""

    @abstractmethod
    async def wait_until_findable(self) -> None:
        """Return once a search finds everything that has been saved by now.

        Some databases take a moment for that. Only what ends right after it saved
        something has to wait, such as a command.
        """


class Storage(ABC):
    """Everything that Team Mind stores: each tenant's records, and what it was told.

    Each call is awaited, and may let other work run. Any of them raises a
    :class:`StorageError` if the database fails. Before :meth:`open` and after
    :meth:`close`, the others raise a :class:`RuntimeError`.
    """

    @abstractmethod
    async def open(self) -> None:
        """Get ready, and make what isn't there yet, with a tenant named "default"."""

    @abstractmethod
    async def close(self) -> None:
        """Let go of everything that is open."""

    # --- Tenants ---

    @abstractmethod
    async def create_tenant(
        self, tenant_id: str, metadata: JsonObject | None = None
    ) -> None:
        """Add a tenant. If there is one with this id, it stays as it is.

        Raises:
            InvalidTenantIdError: The id breaks a rule in
                :mod:`team_mind_mcp.storage.tenant_ids`, or is too close to that of
                another tenant.
        """

    @abstractmethod
    async def list_tenants(self) -> list[Tenant]:
        """List all tenants."""

    @abstractmethod
    async def records_of(self, tenant_id: str) -> RecordStore:
        """The records of a tenant, which can be used until the store is closed.

        After that, they raise a :class:`RuntimeError` too.

        Raises:
            TenantNotFoundError: There is no such tenant.
        """

    # --- Plugins that were added ---

    @abstractmethod
    async def save_plugin(self, plugin: PluginRecord, *, enabled: bool = True) -> None:
        """Save a plugin's record, in place of the one with its name if there is one.

        Args:
            plugin: The plugin, with its options.
            enabled: False for a built-in plugin that has been removed.
        """

    @abstractmethod
    async def enabled_plugins(self) -> list[PluginRecord]:
        """The plugins that were added and not removed since."""

    @abstractmethod
    async def has_plugin(self, name: str) -> bool:
        """Whether a plugin was added or removed while a server ran."""

    @abstractmethod
    async def disable_plugin(self, name: str) -> bool:
        """Note that a plugin was removed, and return whether it has a record."""
