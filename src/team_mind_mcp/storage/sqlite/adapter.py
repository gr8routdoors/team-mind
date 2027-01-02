"""One tenant's records, as the rest of Team Mind reads and writes them."""

import asyncio
import sqlite3
import time
from collections import Counter
from collections.abc import AsyncIterator, Generator, Mapping, Sequence
from contextlib import contextmanager

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.sent_texts import is_outdated, note_removed, note_stored
from team_mind_mcp.storage.errors import SourceChangedError
from team_mind_mcp.storage.interface import RecordStore
from team_mind_mcp.storage.records import (
    NO_FILTERS,
    SENT_TEXT,
    Document,
    DocumentDraft,
    Envelope,
    Feedback,
    FeedbackEntry,
    NearRecord,
    RatedRecord,
    RecordDraft,
    RecordKey,
    RecordScore,
    RecordType,
    Revision,
    SavedSource,
    SearchFilters,
    SourceDraft,
    StoredRecord,
    StoredSource,
    StoredVersion,
    Vector,
)
from team_mind_mcp.storage.sqlite import (
    documents,
    ratings,
    search,
    sent_texts,
    setup,
    sources,
    vectors,
    writes,
)

# A program that waits to write looks every 0.1 seconds whether it can.
_SECONDS_BEFORE_A_PAUSE = 0.2
_SECONDS_OF_A_PAUSE = 0.12

# How many records are read at once by something that goes through all of them.
_RECORDS_AT_A_TIME = 64


def _envelope_of(
    draft: DocumentDraft | RecordDraft, parent_id: int | None = None
) -> Envelope:
    return Envelope(
        content_hash=draft.content_hash,
        plugin_version=draft.plugin_version,
        semantic_type=draft.semantic_type,
        media_type=draft.media_type,
        parent_id=parent_id,
    )


class StorageAdapter(RecordStore):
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

    async def find_source(self, key: RecordKey) -> StoredSource:
        return sources.find(self._connection, key)

    async def replace_source(
        self, source: SourceDraft, *, replacing: Revision
    ) -> SavedSource:
        key = source.document.key
        with self.transaction():
            old = sources.find(self._connection, key)
            if old.revision != replacing:
                raise SourceChangedError(f"Another version of '{key.uri}' is stored")
            # It goes with the old segments, so it is read before they do.
            feedback = {
                segment.id: ratings.read(self._connection, segment.id)
                for segment in old.segments
            }
            self._delete([version.id for version in old.versions])
            saved = self._add_source(source)
            for segment, segment_id in zip(
                source.segments, saved.segment_ids, strict=True
            ):
                if segment.takes_over is None:
                    continue
                if given := feedback.get(segment.takes_over):
                    ratings.hand_over(self._connection, segment_id, given)
            if source.sent:
                self.keep_sent_text(
                    key.uri,
                    key.plugin,
                    source.sent.text,
                    outdated=source.sent.replaces,
                )
        await self.let_others_write()
        return saved

    def _add_source(self, source: SourceDraft) -> SavedSource:
        """Add a document with its segments, inside the caller's transaction."""
        key = source.document.key
        document_id = writes.add_document(
            self._connection,
            key.uri,
            key.plugin,
            key.record_type,
            source.document.metadata,
            _envelope_of(source.document),
        )
        note_stored(self, key.uri, key.plugin)
        segment_ids = [
            self._save(segment.record, parent_id=document_id)
            for segment in source.segments
        ]
        return SavedSource(document_id, segment_ids)

    def _save(self, record: RecordDraft, parent_id: int | None) -> int:
        """Add a record or replace the one with its key, in the caller's transaction."""
        key = record.key
        stored = self.lookup_existing_docs(key.uri, key.plugin, key.record_type)
        if stored:
            record_id = stored[0].id  # Older files can hold more than one.
            self._change_record(record_id, record, parent_id)
            return record_id
        return self._add_record(
            key.uri,
            record.metadata,
            key.plugin,
            key.record_type,
            _envelope_of(record, parent_id),
            vector=record.vector,
            starting_score=record.starting_score,
            half_life_days=record.half_life_days,
        )

    def _change_record(
        self, record_id: int, record: RecordDraft, parent_id: int | None
    ) -> None:
        """Put a new version in place of a record, inside the caller's transaction."""
        self._change_document(
            record_id, record.metadata, _envelope_of(record, parent_id)
        )
        if record.vector is None:
            vectors.remove(self._connection, record_id)
        else:
            vectors.put(self._connection, record_id, record.vector)
        writes.change_half_life(self._connection, record_id, record.half_life_days)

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
            stored = self.lookup_existing_docs(uri, plugin, record_type)
            return self._delete([version.id for version in stored])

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

    async def versions_at(self, uri: str, plugin: str) -> list[StoredVersion]:
        return documents.find_versions(self._connection, uri, plugin)

    def lookup_existing_docs(
        self, uri: str, plugin: str, record_type: str
    ) -> list[StoredVersion]:
        """Tell which versions of a source a plugin stored under a URI as this type."""
        return [
            version
            for version in documents.find_versions(self._connection, uri, plugin)
            if version.record_type == record_type
        ]

    async def documents_at(self, uri: str) -> list[Document]:
        return documents.read_whole(self._connection, uri)

    # --- Searching ---

    async def find_nearest(
        self, vector: Vector, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[NearRecord]:
        return search.find_nearest(self._connection, vector, limit, filters)

    async def find_best_rated(
        self, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[RatedRecord]:
        return search.find_best_rated(self._connection, limit, filters)

    # --- Feedback ---

    async def add_feedback(self, record_id: int, feedback: Feedback) -> RecordScore:
        with self.transaction():
            return ratings.add(self._connection, record_id, feedback)

    async def feedback_at(self, uris: list[str], *, limit: int) -> list[FeedbackEntry]:
        return ratings.read_log(self._connection, uris, limit)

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

    async def has_outdated_vectors(self) -> bool:
        return vectors.are_outdated(self._connection)

    async def count_vectors(self) -> Counter[RecordType]:
        return vectors.count(self._connection)

    async def each_record(self, record_type: RecordType) -> AsyncIterator[StoredRecord]:
        last_id = 0
        while records := documents.read_records_after(
            self._connection, record_type, last_id, _RECORDS_AT_A_TIME
        ):
            for record in records:
                yield record
            last_id = records[-1].id

    async def replace_vector(self, record: StoredRecord, vector: Vector) -> None:
        with self.transaction():
            if documents.find_metadata(self._connection, record.id) == record.metadata:
                vectors.put(self._connection, record.id, vector)

    async def mark_vectors_current(self) -> None:
        vectors.mark_current(self._connection)
