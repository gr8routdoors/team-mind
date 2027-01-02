"""One tenant's records, as the rest of Team Mind reads and writes them."""

import asyncio
import sqlite3
import time
from collections import Counter
from collections.abc import AsyncIterator, Generator
from contextlib import contextmanager
from dataclasses import replace

from team_mind_mcp.storage.errors import SourceChangedError
from team_mind_mcp.storage.interface import RecordStore
from team_mind_mcp.storage.records import (
    NO_FILTERS,
    SENT_TEXT,
    Document,
    Feedback,
    FeedbackEntry,
    NearRecord,
    RatedRecord,
    RecordDraft,
    RecordId,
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
            writes.delete_documents(
                self._connection, [version.id for version in old.versions]
            )
            document_id, segment_ids = self._add_source(source)
            for segment, segment_id in zip(source.segments, segment_ids, strict=True):
                if segment.takes_over is None:
                    continue
                if given := feedback.get(segment.takes_over):
                    ratings.hand_over(self._connection, segment_id, given)
            sent = source.sent or SentText(None, replaces={})
            self._keep_text(key.uri, key.plugin, sent, over_a_newer_one=True)
            saved = SavedSource(
                document_id=document_id,
                segment_ids=segment_ids,
                sent_text=self._read_text_of(key),
            )
        await self.let_others_write()
        return saved

    def _add_source(self, source: SourceDraft) -> tuple[RecordId, list[RecordId]]:
        """Add a document with its segments, inside the caller's transaction."""
        document_id = writes.add_document(self._connection, source.document)
        segment_ids = [
            self._save(replace(segment.record, parent_id=document_id))
            for segment in source.segments
        ]
        return document_id, segment_ids

    async def save(self, record: RecordDraft) -> SavedRecord:
        key = record.key
        with self.transaction():
            stored = documents.find_versions_of(self._connection, key)
            was_its_place = sent_texts.are_places_of(
                self._connection, [version.id for version in stored[:1]], record.sent
            )
            record_id = self._save(record)
            is_whole = documents.is_whole(self._connection, record_id)
            if record.sent and (is_whole or was_its_place):
                self._keep_text(
                    key.uri, key.plugin, record.sent, over_a_newer_one=is_whole
                )
            return SavedRecord(
                id=record_id,
                is_segment=not is_whole,
                sent_text=self._read_text_of(key),
            )

    def _save(self, record: RecordDraft) -> RecordId:
        """Add a record or replace the one with its key, in the caller's transaction."""
        stored = documents.find_versions_of(self._connection, record.key)
        if not stored:
            return self._add_record(record)
        self._change_record(stored[0].id, record)
        return stored[0].id

    def _add_record(self, record: RecordDraft) -> RecordId:
        """Add a record with its weight, inside the caller's transaction."""
        record_id = writes.add_document(self._connection, record, record.parent_id)
        if record.vector is not None:
            vectors.put(self._connection, record_id, record.vector)
        writes.add_weight(
            self._connection, record_id, record.starting_score, record.half_life_days
        )
        return record_id

    def _change_record(self, record_id: RecordId, record: RecordDraft) -> None:
        """Put a new version in place of a record, inside the caller's transaction."""
        self._change_document(record_id, record)
        if record.vector is None:
            vectors.remove(self._connection, record_id)
        else:
            vectors.put(self._connection, record_id, record.vector)
        writes.change_half_life(self._connection, record_id, record.half_life_days)

    def _change_document(self, record_id: RecordId, record: RecordDraft) -> None:
        """Replace all of a record but its vector and weight.

        The record may hold the only copy of a text that was sent in. So that stays,
        unless the new metadata has a text as its ``local_payload``. If the record
        becomes a segment, the text moves to one that isn't.
        """
        text = sent_texts.read_held_by(self._connection, record_id)
        has_to_move = text is not None and record.parent_id is not None
        has_local_payload = isinstance(record.metadata.get("local_payload"), str)
        if text is not None and not (has_local_payload or has_to_move):
            record = replace(record, metadata={**record.metadata, SENT_TEXT: text})
        writes.change_document(self._connection, record_id, record)
        if has_to_move:
            sent_texts.put_back(
                self._connection, record.key.uri, record.key.plugin, text
            )

    async def delete(self, key: RecordKey, sent: SentText | None = None) -> int:
        with self.transaction():
            stored = documents.find_versions_of(self._connection, key)
            doc_ids = [version.id for version in stored]
            were_its_place = sent_texts.are_places_of(self._connection, doc_ids, sent)
            text = self._read_text_of(key)
            count = writes.delete_documents(self._connection, doc_ids)
            sent_texts.put_back(self._connection, key.uri, key.plugin, text)
            if sent and were_its_place:
                self._keep_text(key.uri, key.plugin, sent, over_a_newer_one=False)
            return count

    # --- Reading ---

    async def versions_at(self, uri: str, plugin: str) -> list[StoredVersion]:
        return documents.find_versions(self._connection, uri, plugin)

    async def documents_at(self, uri: str) -> list[Document]:
        return documents.read_whole(self._connection, uri)

    # --- Texts that were sent in ---

    async def sent_texts_at(self, uri: str) -> dict[str, str]:
        return sent_texts.read_copies(self._connection, uri)

    def _read_text_of(self, key: RecordKey) -> str | None:
        """The text that is kept for a plugin under a URI."""
        return sent_texts.read_copies(self._connection, key.uri).get(key.plugin)

    async def keep_sent_text(self, uri: str, plugin: str, sent: SentText) -> None:
        # Mostly there is nothing to change, and then other programs needn't wait.
        if sent_texts.find_changes(
            self._connection, uri, plugin, sent, over_a_newer_one=False
        ):
            with self.transaction():
                self._keep_text(uri, plugin, sent, over_a_newer_one=False)

    def _keep_text(
        self, uri: str, plugin: str, sent: SentText, *, over_a_newer_one: bool
    ) -> None:
        """Keep a text with a plugin's documents, inside the caller's transaction."""
        changes = sent_texts.find_changes(
            self._connection, uri, plugin, sent, over_a_newer_one=over_a_newer_one
        )
        if changes:
            sent_texts.make(self._connection, uri, changes)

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
