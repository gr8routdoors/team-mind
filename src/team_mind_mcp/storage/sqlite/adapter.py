"""One tenant's records, as the rest of Team Mind reads and writes them."""

import asyncio
import sqlite3
import time
from collections import Counter
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.sent_texts import is_outdated, note_removed, note_stored
from team_mind_mcp.storage.records import (
    SENT_TEXT,
    DocumentWithSegments,
    Envelope,
    ExistingDocument,
    FeedbackLogEntry,
    MetadataFilters,
    RecordFeedback,
    SearchFilters,
    SegmentFeedback,
    SimilarityHit,
    StoredRecord,
    WeightHit,
)
from team_mind_mcp.storage.sqlite import (
    documents,
    ratings,
    search,
    sent_texts,
    setup,
    vectors,
    writes,
)

# A program that waits to write looks every 0.1 seconds whether it can.
_SECONDS_BEFORE_A_PAUSE = 0.2
_SECONDS_OF_A_PAUSE = 0.12


class StorageAdapter:
    """The records of one tenant, in an SQLite file."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._in_step = False
        self._seconds_written = 0.0

    # --- Opening and closing ---

    def initialize(self) -> None:
        """Open the file, and bring its tables up to date.

        Raises:
            RuntimeError: The extension for vectors can't be loaded.
        """
        self._conn = setup.connect(self.db_path)
        setup.create_tables(self._conn)

    def close(self) -> None:
        """Close the file, if it is open."""
        if self._conn:
            self._conn.close()
            self._conn = None

    @property
    def _connection(self) -> sqlite3.Connection:
        """The open database.

        Raises:
            RuntimeError: It isn't open.
        """
        if self._conn is None:
            raise RuntimeError("Database not initialized")
        return self._conn

    # --- Writing in steps ---

    @contextmanager
    def transaction(self) -> Generator[None]:
        """Make the writes inside the block one step: all of them, or none.

        Every write method uses this, and a block inside another one belongs to
        it. If the inner block raises, only its own writes are undone.

        Don't ``await`` inside the block. Other work would run in the meantime,
        and its writes would become part of this step.
        """
        conn = self._connection

        if not self._in_step:
            with conn:
                # Taking the write lock at once makes another program's write wait
                # its turn, where a later upgrade of the lock could fail.
                conn.execute("BEGIN IMMEDIATE")
                self._in_step = True
                started = time.monotonic()
                try:
                    yield
                    self._require_open_step()
                finally:
                    self._in_step = False
                    self._seconds_written += time.monotonic() - started
            return

        self._require_open_step()
        conn.execute("SAVEPOINT inner_step")
        try:
            yield
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK TO inner_step")
                conn.execute("RELEASE inner_step")
            raise
        conn.execute("RELEASE inner_step")

    async def let_others_write(self) -> None:
        """Give other work a turn; call it after each source of a large batch.

        Transactions that follow each other without a break would leave another
        program no moment to write, so this pauses once enough time went into them.
        """
        pause = self._seconds_written >= _SECONDS_BEFORE_A_PAUSE
        if pause:
            self._seconds_written = 0.0
        await asyncio.sleep(_SECONDS_OF_A_PAUSE if pause else 0)

    def _require_open_step(self) -> None:
        """Refuse to go on once SQLite has undone the step, as a full disk makes it."""
        if not self._connection.in_transaction:
            raise sqlite3.OperationalError("an earlier error undid this whole step")

    # --- Saving and deleting ---

    def save_parent(
        self,
        uri: str,
        plugin: str,
        record_type: str,
        metadata: JsonObject | None = None,
        content_hash: str | None = None,
        plugin_version: str = "0.0.0",
        semantic_type: str = "",
        media_type: str = "",
    ) -> int:
        """Add a document that only holds its segments, and return its id.

        It has no vector and no weight, so no search finds it. Its segments are saved
        with this id as their ``parent_id``.
        """
        envelope = Envelope(
            content_hash=content_hash,
            plugin_version=plugin_version,
            semantic_type=semantic_type,
            media_type=media_type,
        )
        with self.transaction():
            doc_id = writes.add_document(
                self._connection, uri, plugin, record_type, metadata, envelope
            )
            note_stored(self, uri, plugin)
            return doc_id

    def save_payload(
        self,
        uri: str,
        metadata: JsonObject,
        vector: Sequence[float],
        plugin: str,
        record_type: str,
        parent_id: int | None = None,
        decay_half_life_days: float | None = None,
        content_hash: str | None = None,
        plugin_version: str = "0.0.0",
        semantic_type: str = "",
        media_type: str = "",
        initial_score: float = 0.0,
    ) -> int:
        """Add a record that can be found by its vector, and return its id."""
        envelope = Envelope(
            content_hash=content_hash,
            plugin_version=plugin_version,
            semantic_type=semantic_type,
            media_type=media_type,
            parent_id=parent_id,
        )
        with self.transaction():
            return self._add_record(
                uri,
                metadata,
                plugin,
                record_type,
                envelope,
                vector=vector,
                starting_score=initial_score,
                half_life_days=decay_half_life_days,
            )

    def save_metadata_record(
        self,
        uri: str,
        metadata: JsonObject,
        plugin: str,
        record_type: str,
        parent_id: int | None = None,
        decay_half_life_days: float | None = None,
        content_hash: str | None = None,
        plugin_version: str = "0.0.0",
        semantic_type: str = "",
        media_type: str = "",
        initial_score: float = 0.0,
    ) -> int:
        """Add a record without a vector, and return its id.

        It can be found by its metadata and by its score.
        """
        envelope = Envelope(
            content_hash=content_hash,
            plugin_version=plugin_version,
            semantic_type=semantic_type,
            media_type=media_type,
            parent_id=parent_id,
        )
        with self.transaction():
            return self._add_record(
                uri,
                metadata,
                plugin,
                record_type,
                envelope,
                starting_score=initial_score,
                half_life_days=decay_half_life_days,
            )

    def _add_record(
        self,
        uri: str,
        metadata: JsonObject,
        plugin: str,
        record_type: str,
        envelope: Envelope,
        *,
        vector: Sequence[float] | None = None,
        starting_score: float,
        half_life_days: float | None,
    ) -> int:
        """Add a record with its weight, inside the caller's transaction."""
        doc_id = writes.add_document(
            self._connection, uri, plugin, record_type, metadata, envelope
        )
        if vector is not None:
            vectors.put(self._connection, doc_id, vector)
        writes.add_weight(self._connection, doc_id, starting_score, half_life_days)
        if envelope.parent_id is None:
            note_stored(self, uri, plugin)
        return doc_id

    def update_payload(
        self,
        doc_id: int,
        metadata: JsonObject,
        vector: Sequence[float],
        content_hash: str | None = None,
        plugin_version: str | None = None,
        semantic_type: str | None = None,
        media_type: str | None = None,
        parent_id: int | None = None,
    ) -> None:
        """Replace a record's metadata and vector. Its score and ratings stay.

        What is given as None stays too.
        """
        envelope = Envelope(
            content_hash=content_hash,
            plugin_version=plugin_version,
            semantic_type=semantic_type,
            media_type=media_type,
            parent_id=parent_id,
        )
        with self.transaction():
            self._change_document(doc_id, metadata, envelope)
            vectors.put(self._connection, doc_id, vector)

    def update_metadata(
        self,
        doc_id: int,
        metadata: JsonObject,
        content_hash: str | None = None,
        plugin_version: str | None = None,
        semantic_type: str | None = None,
        media_type: str | None = None,
        parent_id: int | None = None,
        *,
        drop_vector: bool = False,
    ) -> None:
        """Replace a record's metadata. Its score and ratings stay.

        What is given as None stays too, and so does the vector unless ``drop_vector``
        is set. That is for a record whose type no longer names a text to search by.
        """
        envelope = Envelope(
            content_hash=content_hash,
            plugin_version=plugin_version,
            semantic_type=semantic_type,
            media_type=media_type,
            parent_id=parent_id,
        )
        with self.transaction():
            self._change_document(doc_id, metadata, envelope)
            if drop_vector:
                vectors.remove(self._connection, doc_id)

    def _change_document(
        self, doc_id: int, metadata: JsonObject, envelope: Envelope
    ) -> None:
        """Replace a document's metadata, inside the caller's transaction.

        The document may hold the only copy of a text that was sent in. So that stays,
        unless the new metadata has a text as its ``local_payload``. If the document
        becomes a segment, the text moves to one that isn't.
        """
        before = sent_texts.read_holder(self._connection, doc_id)
        becomes_a_segment = envelope.parent_id is not None and not before.is_segment
        has_local_payload = isinstance(metadata.get("local_payload"), str)
        if before.text is not None and not (has_local_payload or becomes_a_segment):
            metadata = {**metadata, SENT_TEXT: before.text}

        writes.change_document(self._connection, doc_id, metadata, envelope)

        uri, plugin = before.uri, before.plugin
        if not before.is_segment and not becomes_a_segment:
            note_stored(self, uri, plugin)
        elif becomes_a_segment and before.text is not None:
            if not is_outdated(self, uri, plugin, before.text):
                self.move_sent_text(uri, plugin, before.text)
        elif becomes_a_segment and before.has_local_payload:
            note_removed(self, uri, plugin, None)

    def set_decay_half_life(self, doc_id: int, days: float | None) -> None:
        """Set how fast a record's score fades; its score and age stay as they are.

        Args:
            doc_id: The record's id. A segment parent has no score, so it is skipped.
            days: The half-life in days, or None for a score that doesn't fade.
        """
        with self.transaction():
            writes.change_half_life(self._connection, doc_id, days)

    def delete_by_uri(self, uri: str, plugin: str, record_type: str) -> int:
        """Delete what a plugin stored under a URI as this record type.

        The segments of a document go with it. Returns how many records were deleted,
        segments included.
        """
        with self.transaction():
            stored = documents.find_versions(self._connection, uri, plugin, record_type)
            return self._delete([document["id"] for document in stored])

    def delete_by_id(self, doc_id: int) -> int:
        """Delete a record, and its segments if it has any.

        Returns how many records were deleted, which is 0 if there is no such record.
        """
        with self.transaction():
            if documents.find_metadata(self._connection, doc_id) is None:
                return 0
            return self._delete([doc_id])

    def _delete(self, doc_ids: list[int]) -> int:
        """Delete documents, inside the caller's transaction.

        They are all of one plugin, under one URI.
        """
        holders = [sent_texts.read_holder(self._connection, each) for each in doc_ids]
        count = writes.delete_documents(self._connection, doc_ids)
        text = next((each.text for each in holders if each.text is not None), None)
        if text is not None or any(each.has_local_payload for each in holders):
            note_removed(self, holders[0].uri, holders[0].plugin, text)
        return count

    # --- Reading ---

    def lookup_existing_docs(
        self, uri: str, plugin: str, record_type: str
    ) -> list[ExistingDocument]:
        """Tell which versions of a source a plugin stored under a URI as this type."""
        return documents.find_versions(self._connection, uri, plugin, record_type)

    def find_root_documents(self, uri: str) -> list[int]:
        """Return the ids of the documents stored under a URI, oldest first.

        A segment's URI finds the document that the segment belongs to.
        """
        return documents.find_roots(self._connection, uri)

    def get_document_with_segments(self, doc_id: int) -> DocumentWithSegments:
        """Read a document with its segments in order, without the hidden ones.

        The id can be that of a segment too. A document is read even if it is hidden
        itself, and says so.

        Raises:
            ValueError: There is no such document.
        """
        return documents.read_whole(self._connection, doc_id)

    # --- Searching ---

    def retrieve_by_vector_similarity(
        self,
        target_vector: Sequence[float],
        limit: int = 5,
        plugins: list[str] | None = None,
        record_types: list[str] | None = None,
        metadata_filters: MetadataFilters | None = None,
    ) -> list[SimilarityHit]:
        """Find the records nearest to a vector, ranked by their score as well.

        Hidden records are left out. A record passes the metadata filters if it has
        each of these fields, with a value that is equal and of the same type.

        Raises:
            ValueError: The limit is more than one search can find, or a filter's name
                has something else in it than letters, digits and underscores.
        """
        filters = SearchFilters(
            plugins=plugins, record_types=record_types, metadata=metadata_filters
        )
        return search.find_nearest(self._connection, target_vector, limit, filters)

    def retrieve_by_weight(
        self,
        limit: int = 5,
        plugins: list[str] | None = None,
        record_types: list[str] | None = None,
        metadata_filters: MetadataFilters | None = None,
    ) -> list[WeightHit]:
        """Find the records with the best scores, by what time has left of each.

        The filters are those of :meth:`retrieve_by_vector_similarity`. A document
        that only holds its segments has no score, so it isn't among them.
        """
        filters = SearchFilters(
            plugins=plugins, record_types=record_types, metadata=metadata_filters
        )
        return search.find_best_rated(self._connection, limit, filters)

    # --- Feedback ---

    def update_weight(
        self,
        doc_id: int,
        signal: int,
        *,
        tombstone: bool | None = None,
        reason: str | None = None,
    ) -> RecordFeedback:
        """Rate a record, hide it or show it again, and keep the call in the log.

        A signal of 0 given together with ``tombstone`` is no rating: the record is
        hidden or shown again, and its score stays as it is.

        Raises:
            ValueError: There is no such record, or it only holds its segments.
        """
        with self.transaction():
            return ratings.add(
                self._connection, doc_id, signal, tombstone=tombstone, reason=reason
            )

    def read_feedback_log(self, uris: list[str], limit: int) -> list[FeedbackLogEntry]:
        """List the feedback given on a document and its segments, newest first.

        Feedback on a record that has been removed since is listed too.

        Args:
            uris: The URI of a document, or of a segment that it has now, in each
                spelling that it may be stored under.
            limit: The most entries to return.
        """
        return ratings.read_log(self._connection, uris, limit)

    def read_segment_feedback(
        self, uri: str, plugin: str, record_type: str
    ) -> list[SegmentFeedback]:
        """List a source's segments with their feedback, hidden ones included.

        For a plugin that is about to replace them; see :meth:`restore_feedback`.

        Args:
            uri: The URI of the whole document.
            plugin: The plugin that stored it.
            record_type: The record type of the whole document.
        """
        return ratings.read_of_segments(self._connection, uri, plugin, record_type)

    def restore_feedback(self, doc_id: int, feedback: RecordFeedback) -> None:
        """Give a record the feedback that :meth:`read_segment_feedback` returned.

        It replaces the record's starting score, which is already part of it. What
        was logged about the old record is from now on about this one.

        Raises:
            ValueError: There is no such record, or it only holds its segments.
        """
        with self.transaction():
            ratings.hand_over(self._connection, doc_id, feedback)

    # --- Texts that were sent in ---

    def keep_sent_text(
        self,
        uri: str,
        plugin: str,
        text: str | None,
        *,
        outdated: Mapping[str, str] | None = None,
    ) -> None:
        """Make a text the whole content of what a plugin stored under a URI.

        Each plugin that stored the text has a copy of its own, so that it stays when
        another plugin's documents are deleted. A plugin with a ``local_payload`` of
        its own gets none. Nothing changes if the plugin stored no document under the
        URI.

        Args:
            uri: The URI that was ingested.
            plugin: The plugin that ingested it.
            text: The text that was sent in, or None if the plugin read the
                content from its source.
            outdated: The copies of an earlier text that are removed, by the plugin
                that has them. By default, that is every other text.
        """
        if text is None and not self.read_sent_texts(uri):
            return  # Most sources: nothing to remove, so no write lock to wait for.
        with self.transaction():
            sent_texts.keep(self._connection, uri, plugin, text, outdated)

    def move_sent_text(self, uri: str, plugin: str, text: str) -> None:
        """Keep a text on another document of a plugin, as the one that held it is gone.

        Nothing changes if the plugin has no document left under the URI, or if it
        has a copy of a text there by now.
        """
        with self.transaction():
            if plugin not in self.read_sent_texts(uri):
                self.keep_sent_text(uri, plugin, text, outdated={})

    def read_sent_texts(self, uri: str) -> dict[str, str]:
        """Return the texts that were sent in for a URI, by the plugin that has a copy.

        Plugins only have different ones if they were at work at different times.
        """
        return sent_texts.read_copies(self._connection, uri)

    # --- Upkeep of the vectors ---

    def has_outdated_vectors(self) -> bool:
        """Whether vectors may be from an older version, which can't be searched."""
        return vectors.are_outdated(self._connection)

    def mark_vectors_current(self) -> None:
        """Note that every vector is of the current version."""
        vectors.mark_current(self._connection)

    def count_vectors(self) -> Counter[str]:
        """Count the records that have a vector by record type (``plugin:type``)."""
        return vectors.count(self._connection)

    def read_records(
        self, plugin: str, record_type: str, *, after_id: int, limit: int
    ) -> list[StoredRecord]:
        """Read the ``id`` and ``metadata`` of the next records of a type, by id.

        Documents that only hold their segments aren't among them.
        """
        return documents.read_records_after(
            self._connection, plugin, record_type, after_id, limit
        )

    def replace_vector(
        self, doc_id: int, metadata: JsonObject, vector: Sequence[float]
    ) -> None:
        """Replace a record's vector, unless the record has changed or gone.

        Args:
            doc_id: The record's id.
            metadata: The metadata that the vector was made from.
            vector: The new vector.
        """
        with self.transaction():
            if documents.find_metadata(self._connection, doc_id) == metadata:
                vectors.put(self._connection, doc_id, vector)
