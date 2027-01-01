import asyncio
import json
import re
import sqlite3
import struct
import time
from collections import Counter
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import TypeAlias, TypedDict

import sqlite_vec

from team_mind_mcp.embedding import VECTORS_VERSION
from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.sent_texts import is_outdated, note_removed, note_stored

_SAFE_METADATA_KEY_RE = re.compile(r"[A-Za-z0-9_]+")

# The metadata key for a text that was sent in with its document. Reserved for
# the pipeline; a plugin that keeps a text itself uses ``local_payload``.
SENT_TEXT = "_sent_text"

# Another program, such as the command line, may be writing a large document.
_SECONDS_TO_WAIT_FOR_LOCK = 10

# A program that waits to write looks every 0.1 seconds whether it can.
_SECONDS_BEFORE_A_PAUSE = 0.2
_SECONDS_OF_A_PAUSE = 0.12

# The metadata fields that a record needs, each with its exact value.
MetadataFilters: TypeAlias = Mapping[str, str | float | bool]


class ExistingDocument(TypedDict):
    """Which version of its source a stored document was made from, and by what."""

    id: int
    content_hash: str | None
    plugin_version: str | None


class StoredRecord(TypedDict):
    """A record as its plugin wrote it."""

    id: int
    metadata: JsonObject


class SearchHit(TypedDict):
    """A record that a search found."""

    id: int
    uri: str
    plugin: str
    record_type: str
    metadata: JsonObject
    usage_score: float
    parent_id: int | None


class SimilarityHit(SearchHit):
    """A record that is close to what was searched for. A lower rank is better."""

    score: float
    final_rank: float


class WeightHit(SearchHit):
    """A record found by its score alone. A higher rank is better."""

    weight_rank: float


class RecordFeedback(TypedDict):
    """What all the feedback on a record comes to."""

    doc_id: int
    usage_score: float
    signal_count: int
    tombstoned: bool
    last_accessed: str | None


class FeedbackLogEntry(TypedDict):
    """One feedback call; see :meth:`StorageAdapter.read_feedback_log`."""

    doc_id: int
    uri: str
    plugin: str
    record_type: str
    signal: int
    tombstone: bool | None
    reason: str | None
    created_at: str


class SegmentFeedback(TypedDict):
    """A segment's content, with its feedback if it was ever rated or hidden."""

    metadata: JsonObject
    feedback: RecordFeedback | None


class ParentDocument(TypedDict):
    """A whole document, with the average score of its segments if it has any."""

    id: int
    uri: str
    plugin: str
    record_type: str
    metadata: JsonObject
    aggregate_score: float | None
    segment_count: int
    tombstoned: bool


class Segment(TypedDict):
    """A part of a document that is found and rated by itself."""

    id: int
    uri: str
    record_type: str
    metadata: JsonObject
    usage_score: float


class DocumentWithSegments(TypedDict):
    """A document and its segments in order, without the hidden ones."""

    parent: ParentDocument
    segments: list[Segment]


class AggregateScore(TypedDict):
    """The scores of a document's segments. Without segments there are none."""

    parent_id: int
    aggregate_score: float | None
    segment_count: int
    min_score: float | None
    max_score: float | None


def _metadata_condition(key: str, value: str | float) -> tuple[str, list[str | float]]:
    """The SQL condition, and its parameters, for a metadata field to be a value.

    SQLite has no booleans and reads a list as text, so the type is compared too.

    Raises:
        ValueError: The key can't be used in a filter.
    """
    if not _SAFE_METADATA_KEY_RE.fullmatch(key):
        raise ValueError(
            f"Invalid metadata filter key {key!r}: "
            "only alphanumeric characters and underscores are allowed"
        )
    field_type = f"json_type(d.metadata, '$.{key}')"
    if isinstance(value, bool):
        return f"{field_type} = ?", ["true" if value else "false"]
    types = "('text')" if isinstance(value, str) else "('integer', 'real')"
    is_equal = f"json_extract(d.metadata, '$.{key}') = ?"
    return f"({field_type} IN {types} AND {is_equal})", [value]


class StorageAdapter:
    """Embedded SQLite storage for tracking documents and vector embeddings."""

    # How many of the nearest records are ranked for each one returned, so that
    # a score can lift a record over nearer ones.
    KNN_OVERFETCH_MULTIPLIER = 4

    # The most neighbors that sqlite-vec finds in one search.
    MAX_NEIGHBORS = 4096

    # The range of a feedback signal, which is also the range of a score.
    MIN_SIGNAL = -5.0
    MAX_SIGNAL = 5.0

    # How much usage_score influences ranking relative to vector distance.
    WEIGHT_INFLUENCE = 0.1

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._in_step = False
        self._seconds_written = 0.0

    @property
    def _connection(self) -> sqlite3.Connection:
        """The open database.

        Raises:
            RuntimeError: It isn't open.
        """
        if self._conn is None:
            raise RuntimeError("Database not initialized")
        return self._conn

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=_SECONDS_TO_WAIT_FOR_LOCK)
        # Otherwise a transaction that outgrows SQLite's cache locks out every other
        # program that wants to read, until it ends.
        conn.execute("PRAGMA cache_spill = OFF")
        allow = True  # It is taken by position only.
        conn.enable_load_extension(allow)
        try:
            sqlite_vec.load(conn)
        except Exception as e:
            conn.close()
            raise RuntimeError(
                f"Missing dependency or failed to load sqlite-vec: {e}"
            ) from e
        return conn

    def initialize(self) -> None:
        """Creates required tables and checks for sqlite-vec extension."""
        self._conn = self._get_connection()

        with self._conn:
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    uri TEXT NOT NULL,
                    plugin TEXT NOT NULL DEFAULT '',
                    record_type TEXT NOT NULL DEFAULT '',
                    metadata JSON,
                    content_hash TEXT,
                    plugin_version TEXT DEFAULT '0.0.0',
                    semantic_type TEXT NOT NULL DEFAULT '',
                    media_type TEXT NOT NULL DEFAULT '',
                    parent_id INTEGER REFERENCES documents(id)
                )
            """)

            # Migrate existing databases: add columns if missing
            cursor = self._conn.execute("PRAGMA table_info(documents)")
            existing_columns = {row[1] for row in cursor.fetchall()}
            if "plugin" not in existing_columns:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN plugin TEXT NOT NULL DEFAULT ''"
                )
            if "doctype" in existing_columns:
                self._conn.execute(
                    "ALTER TABLE documents RENAME COLUMN doctype TO record_type"
                )
                self._conn.execute("DROP INDEX IF EXISTS idx_documents_doctype")
                self._conn.execute("DROP INDEX IF EXISTS idx_documents_plugin_doctype")
                self._conn.execute(
                    "DROP INDEX IF EXISTS idx_documents_uri_plugin_doctype"
                )
            if (
                "record_type" not in existing_columns
                and "doctype" not in existing_columns
            ):
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN record_type TEXT NOT NULL "
                    "DEFAULT ''"
                )
            if "content_hash" not in existing_columns:
                self._conn.execute("ALTER TABLE documents ADD COLUMN content_hash TEXT")
            if "plugin_version" not in existing_columns:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN plugin_version TEXT DEFAULT "
                    "'0.0.0'"
                )
            if "semantic_type" not in existing_columns:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN semantic_type TEXT NOT NULL "
                    "DEFAULT ''"
                )
            if "media_type" not in existing_columns:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN media_type TEXT NOT NULL "
                    "DEFAULT ''"
                )
            if "parent_id" not in existing_columns:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN parent_id INTEGER REFERENCES "
                    "documents(id)"
                )

            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_documents_plugin
                ON documents(plugin)
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_documents_record_type
                ON documents(record_type)
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_documents_plugin_record_type
                ON documents(plugin, record_type)
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_documents_uri_plugin_record_type
                ON documents(uri, plugin, record_type)
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_documents_semantic_type
                ON documents(semantic_type)
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_documents_parent_id
                ON documents(parent_id)
            """)
            self._conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS vec_documents USING vec0(
                    id INTEGER PRIMARY KEY,
                    embedding float[768]
                )
            """)

            # Weighting tables
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS doc_weights (
                    doc_id INTEGER PRIMARY KEY REFERENCES documents(id),
                    usage_score REAL DEFAULT 0.0,
                    signal_count INTEGER DEFAULT 0,
                    last_accessed TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    tombstoned INTEGER DEFAULT 0,
                    decay_half_life_days REAL
                )
            """)

            # Migrate existing doc_weights: add signal_count if missing
            cursor = self._conn.execute("PRAGMA table_info(doc_weights)")
            weight_columns = {row[1] for row in cursor.fetchall()}
            if "signal_count" not in weight_columns:
                self._conn.execute(
                    "ALTER TABLE doc_weights ADD COLUMN signal_count INTEGER DEFAULT 0"
                )
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_doc_weights_tombstoned
                ON doc_weights(tombstoned)
            """)

            # No reference to documents: an entry outlives the record it is about.
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS feedback_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL,
                    uri TEXT NOT NULL,
                    plugin TEXT NOT NULL,
                    record_type TEXT NOT NULL,
                    signal INTEGER NOT NULL,
                    tombstone INTEGER,
                    reason TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_feedback_log_doc_id
                ON feedback_log(doc_id)
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_feedback_log_uri
                ON feedback_log(uri)
            """)
            if self.has_outdated_vectors() and not self.count_vectors():
                self.mark_vectors_current()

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
        """Create a parent document — no vector embedding, no weight row.

        Returns the document ID for child segments to reference via parent_id.
        """

        with self.transaction():
            cursor = self._connection.execute(
                "INSERT INTO documents (uri, plugin, record_type, metadata, "
                "content_hash, plugin_version, semantic_type, media_type, parent_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL) RETURNING id",
                (
                    uri,
                    plugin,
                    record_type,
                    json.dumps(metadata) if metadata is not None else None,
                    content_hash,
                    plugin_version,
                    semantic_type,
                    media_type,
                ),
            )
            doc_id = cursor.fetchone()[0]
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
        """Saves a document, its embedding vector, and initializes its weight row."""
        conn = self._connection

        if parent_id is not None:
            row = conn.execute(
                "SELECT id FROM documents WHERE id = ?", (parent_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"No document with id={parent_id}")

        with self.transaction():
            cursor = conn.execute(
                "INSERT INTO documents (uri, plugin, record_type, metadata, "
                "content_hash, plugin_version, semantic_type, media_type, "
                "parent_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    uri,
                    plugin,
                    record_type,
                    json.dumps(metadata),
                    content_hash,
                    plugin_version,
                    semantic_type,
                    media_type,
                    parent_id,
                ),
            )
            doc_id = cursor.fetchone()[0]

            vec_bytes = struct.pack(f"{len(vector)}f", *vector)
            conn.execute(
                "INSERT INTO vec_documents (id, embedding) VALUES (?, ?)",
                (doc_id, vec_bytes),
            )

            # Auto-create weight row
            conn.execute(
                (
                    "INSERT INTO doc_weights (doc_id, usage_score, "
                    "decay_half_life_days) VALUES (?, ?, ?)"
                ),
                (doc_id, initial_score, decay_half_life_days),
            )
            if parent_id is None:
                note_stored(self, uri, plugin)

            return doc_id

    def _update_document_row(
        self,
        doc_id: int,
        metadata: JsonObject,
        *,
        content_hash: str | None,
        plugin_version: str | None,
        semantic_type: str | None,
        media_type: str | None,
        parent_id: int | None,
    ) -> None:
        """Update a document row inside the caller's transaction.

        Metadata is always replaced, except for a text that was sent in: the row may
        hold the only copy, so it stays unless the new metadata has a text as its
        ``local_payload``. If the row becomes a segment, the text moves to a document
        that isn't one. An envelope field given as None keeps its stored value.
        """
        conn = self._connection
        if parent_id == doc_id:
            raise ValueError(f"Document id={doc_id} cannot be its own parent")

        required_ids = [doc_id] if parent_id is None else [doc_id, parent_id]
        for required_id in required_ids:
            row = conn.execute(
                "SELECT id FROM documents WHERE id = ?", (required_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"No document with id={required_id}")

        uri, plugin, old_parent_id, sent_text, had_its_own = conn.execute(
            "SELECT uri, plugin, parent_id, json_extract(metadata, ?), "
            "json_type(metadata, '$.local_payload') IS 'text' "
            "FROM documents WHERE id = ?",
            (f"$.{SENT_TEXT}", doc_id),
        ).fetchone()
        keeps_its_own = isinstance(metadata.get("local_payload"), str)
        becomes_a_segment = parent_id is not None and old_parent_id is None
        if sent_text is not None and not (keeps_its_own or becomes_a_segment):
            metadata = {**metadata, SENT_TEXT: sent_text}

        conn.execute(
            "UPDATE documents SET metadata = ?, "
            "content_hash = COALESCE(?, content_hash), "
            "plugin_version = COALESCE(?, plugin_version), "
            "semantic_type = COALESCE(?, semantic_type), "
            "media_type = COALESCE(?, media_type), "
            "parent_id = COALESCE(?, parent_id) "
            "WHERE id = ?",
            (
                json.dumps(metadata),
                content_hash,
                plugin_version,
                semantic_type,
                media_type,
                parent_id,
                doc_id,
            ),
        )
        if parent_id is None and old_parent_id is None:
            note_stored(self, uri, plugin)
        if becomes_a_segment and sent_text is not None:
            if not is_outdated(self, uri, plugin, sent_text):
                self.move_sent_text(uri, plugin, sent_text)
        elif becomes_a_segment and had_its_own:
            note_removed(self, uri, plugin, None)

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
        """Update an existing document's metadata and vector in place.

        The plugin/record_type/uri are immutable — only content changes.
        Preserves the existing weight row (usage_score, tombstone, etc.).
        ``content_hash`` and the other envelope fields are refreshed when given,
        so idempotency and version comparisons stay accurate; None leaves the
        stored value as it is. The vector is created if the row had none.
        """
        with self.transaction():
            self._update_document_row(
                doc_id,
                metadata,
                content_hash=content_hash,
                plugin_version=plugin_version,
                semantic_type=semantic_type,
                media_type=media_type,
                parent_id=parent_id,
            )

            self._set_vector(doc_id, vector)

    def _set_vector(self, doc_id: int, vector: Sequence[float]) -> None:
        """Replace a row's vector inside the caller's transaction.

        The row may have none yet, when its record type only gained an
        ``embed_source`` after it was written.
        """
        vec_bytes = struct.pack(f"{len(vector)}f", *vector)
        has_vector = self._connection.execute(
            "SELECT 1 FROM vec_documents WHERE id = ?", (doc_id,)
        ).fetchone()
        if has_vector:
            self._connection.execute(
                "UPDATE vec_documents SET embedding = ? WHERE id = ?",
                (vec_bytes, doc_id),
            )
        else:
            self._connection.execute(
                "INSERT INTO vec_documents (id, embedding) VALUES (?, ?)",
                (doc_id, vec_bytes),
            )

    def has_outdated_vectors(self) -> bool:
        """Whether some vectors may be from an older version, which can't be searched.

        SQLite's ``user_version``, a number that each database file has for its
        program to use, holds the ``VECTORS_VERSION`` of the vectors.
        """
        [version] = self._connection.execute("PRAGMA user_version").fetchone()
        return version != VECTORS_VERSION

    def mark_vectors_current(self) -> None:
        """Note that every vector is of the current ``VECTORS_VERSION``."""
        self._connection.execute(f"PRAGMA user_version = {VECTORS_VERSION:d}")

    def count_vectors(self) -> Counter[str]:
        """Count the records that have a vector by record type (``plugin:type``)."""
        return Counter(
            dict(
                self._connection.execute(
                    "SELECT d.plugin || ':' || d.record_type, COUNT(*) "
                    "FROM vec_documents v JOIN documents d ON d.id = v.id GROUP BY 1"
                )
            )
        )

    def read_records(
        self, plugin: str, record_type: str, *, after_id: int, limit: int
    ) -> list[StoredRecord]:
        """Read the ``id`` and ``metadata`` of the next records of a type, by id.

        Parents aren't among them, since they only hold their segments.
        """
        rows = self._connection.execute(
            "SELECT d.id, d.metadata FROM documents d "
            "JOIN doc_weights w ON w.doc_id = d.id "
            "WHERE d.plugin = ? AND d.record_type = ? AND d.id > ? "
            "ORDER BY d.id LIMIT ?",
            (plugin, record_type, after_id, limit),
        )
        return [
            {"id": doc_id, "metadata": json.loads(metadata) if metadata else {}}
            for doc_id, metadata in rows
        ]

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
            row = self._connection.execute(
                "SELECT metadata FROM documents WHERE id = ?", (doc_id,)
            ).fetchone()
            if row and (json.loads(row[0]) if row[0] else {}) == metadata:
                self._set_vector(doc_id, vector)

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
        """Save a metadata-only document (document row + weight row, NO vector).

        Mirrors :meth:`save_payload` but writes no ``vec_documents`` row — used
        for record types with no ``embed_source``. The record is still findable
        via metadata search (``json_extract``) and ranked via its weight row.
        """
        conn = self._connection

        if parent_id is not None:
            row = conn.execute(
                "SELECT id FROM documents WHERE id = ?", (parent_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"No document with id={parent_id}")

        with self.transaction():
            cursor = conn.execute(
                "INSERT INTO documents (uri, plugin, record_type, metadata, "
                "content_hash, plugin_version, semantic_type, media_type, parent_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    uri,
                    plugin,
                    record_type,
                    json.dumps(metadata),
                    content_hash,
                    plugin_version,
                    semantic_type,
                    media_type,
                    parent_id,
                ),
            )
            doc_id = cursor.fetchone()[0]

            # Auto-create weight row (no vector row for metadata-only records)
            conn.execute(
                (
                    "INSERT INTO doc_weights (doc_id, usage_score, "
                    "decay_half_life_days) VALUES (?, ?, ?)"
                ),
                (doc_id, initial_score, decay_half_life_days),
            )
            if parent_id is None:
                note_stored(self, uri, plugin)

            return doc_id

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
        """Update a document's metadata in place, without writing a vector.

        Preserves the weight row. ``content_hash`` and the other envelope fields
        are refreshed when given; None leaves the stored value as it is. A
        stored vector is kept unless ``drop_vector`` is set, which is for a
        record that no longer declares any text to embed.
        """
        with self.transaction():
            self._update_document_row(
                doc_id,
                metadata,
                content_hash=content_hash,
                plugin_version=plugin_version,
                semantic_type=semantic_type,
                media_type=media_type,
                parent_id=parent_id,
            )

            if drop_vector:
                self._connection.execute(
                    "DELETE FROM vec_documents WHERE id = ?", (doc_id,)
                )

    def set_decay_half_life(self, doc_id: int, days: float | None) -> None:
        """Set how fast a record's score fades; its score and age stay as they are.

        Args:
            doc_id: The record's id. A segment parent has no score, so it is skipped.
            days: The half-life in days, or None for a score that doesn't fade.
        """
        with self.transaction():
            self._connection.execute(
                "UPDATE doc_weights SET decay_half_life_days = ? WHERE doc_id = ?",
                (days, doc_id),
            )

    def delete_by_uri(
        self,
        uri: str,
        plugin: str,
        record_type: str,
    ) -> int:
        """Delete what a plugin stored under a URI as this record type.

        The segments of a parent go with it. Returns how many records were deleted,
        segments included.
        """
        conn = self._connection

        with self.transaction():
            # Find all matching doc IDs
            cursor = conn.execute(
                "SELECT id, parent_id IS NULL "
                "AND json_type(metadata, '$.local_payload') IS 'text' "
                "FROM documents WHERE uri = ? AND plugin = ? AND record_type = ?",
                (uri, plugin, record_type),
            )
            rows = cursor.fetchall()
            doc_ids = [row[0] for row in rows]

            if not doc_ids:
                return 0
            sent_text = self.read_sent_texts(uri).get(plugin)

            # Collect child IDs for any parent documents
            all_ids = list(doc_ids)
            for parent_id in doc_ids:
                child_cursor = conn.execute(
                    "SELECT id FROM documents WHERE parent_id = ?",
                    (parent_id,),
                )
                child_ids = [row[0] for row in child_cursor.fetchall()]
                all_ids.extend(child_ids)

            placeholders = ",".join("?" for _ in all_ids)

            # Delete weights, vectors, then documents (children first, then parents)
            conn.execute(
                f"DELETE FROM doc_weights WHERE doc_id IN ({placeholders})",
                all_ids,
            )
            conn.execute(
                f"DELETE FROM vec_documents WHERE id IN ({placeholders})",
                all_ids,
            )
            conn.execute(
                f"DELETE FROM documents WHERE id IN ({placeholders})",
                all_ids,
            )
            if sent_text is not None or any(had_its_own for _, had_its_own in rows):
                note_removed(self, uri, plugin, sent_text)

            return len(all_ids)

    def delete_by_id(self, doc_id: int) -> int:
        """Delete a single document by ID.

        If parent (has children): cascades — deletes all children then parent.
        If segment (has parent_id): surgical — deletes only this segment.
        If standalone: deletes just this document.

        Returns total count of deleted documents. Returns 0 if doc_id not found.
        """
        conn = self._connection

        with self.transaction():
            # Check if the document exists
            row = conn.execute(
                "SELECT uri, plugin, json_extract(metadata, ?), parent_id IS NULL "
                "AND json_type(metadata, '$.local_payload') IS 'text' "
                "FROM documents WHERE id = ?",
                (f"$.{SENT_TEXT}", doc_id),
            ).fetchone()
            if row is None:
                return 0
            uri, plugin, sent_text, had_its_own = row

            # Find any children of this document
            child_cursor = conn.execute(
                "SELECT id FROM documents WHERE parent_id = ?", (doc_id,)
            )
            child_ids = [r[0] for r in child_cursor.fetchall()]

            all_ids = [*child_ids, doc_id]
            placeholders = ",".join("?" for _ in all_ids)

            # Delete weights, vectors, then documents
            conn.execute(
                f"DELETE FROM doc_weights WHERE doc_id IN ({placeholders})",
                all_ids,
            )
            conn.execute(
                f"DELETE FROM vec_documents WHERE id IN ({placeholders})",
                all_ids,
            )
            conn.execute(
                f"DELETE FROM documents WHERE id IN ({placeholders})",
                all_ids,
            )
            if sent_text is not None or had_its_own:
                note_removed(self, uri, plugin, sent_text)

            return len(all_ids)

    def lookup_existing_docs(
        self,
        uri: str,
        plugin: str,
        record_type: str,
    ) -> list[ExistingDocument]:
        """Look up existing documents for a URI+plugin+record_type combo.

        Returns a list of dicts with id, content_hash, and plugin_version
        for each matching row. Used by the pipeline to build IngestionContext.
        """

        cursor = self._connection.execute(
            "SELECT id, content_hash, plugin_version FROM documents "
            "WHERE uri = ? AND plugin = ? AND record_type = ?",
            (uri, plugin, record_type),
        )
        return [
            {
                "id": row[0],
                "content_hash": row[1],
                "plugin_version": row[2],
            }
            for row in cursor.fetchall()
        ]

    def update_weight(
        self,
        doc_id: int,
        signal: int,
        *,
        tombstone: bool | None = None,
        reason: str | None = None,
    ) -> RecordFeedback:
        """Apply a feedback signal using cumulative moving average.

        Each signal is averaged into usage_score proportionally:
          new_count = old_count + 1
          new_score = old_score + (signal - old_score) / new_count

        This naturally bounds usage_score to [-5, +5] (the signal range)
        and gives each signal proportional weight.

        A starting score (``initial_score``) counts too: the first signal is
        added to it. The averaging then makes it matter less with each signal:
        after n signals, their average plus 1/n of the starting score. The first
        sum is held within the signal range as well, which can cut the starting
        score off.

        A signal of 0 given together with ``tombstone`` is no rating: the record is
        hidden or shown again, and its score stays as it is.

        Each call is also kept by itself, with its ``reason``; see
        :meth:`read_feedback_log`.
        """
        conn = self._connection

        with self.transaction():
            row = conn.execute(
                (
                    "SELECT doc_id, usage_score, signal_count, tombstoned FROM "
                    "doc_weights WHERE doc_id = ?"
                ),
                (doc_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"No weight entry for doc_id={doc_id}")

            old_score = row[1]
            old_count = row[2]
            new_count = old_count + 1
            if signal == 0 and tombstone is not None:
                new_score, new_count = old_score, old_count
            elif old_count == 0:
                new_score = old_score + signal
            else:
                new_score = old_score + (signal - old_score) / new_count
            new_score = max(self.MIN_SIGNAL, min(self.MAX_SIGNAL, new_score))

            if tombstone is not None:
                conn.execute(
                    """UPDATE doc_weights
                       SET usage_score = ?, signal_count = ?,
                           last_accessed = datetime('now'), tombstoned = ?
                       WHERE doc_id = ?""",
                    (new_score, new_count, 1 if tombstone else 0, doc_id),
                )
            else:
                conn.execute(
                    """UPDATE doc_weights
                       SET usage_score = ?, signal_count = ?,
                           last_accessed = datetime('now')
                       WHERE doc_id = ?""",
                    (new_score, new_count, doc_id),
                )

            self._log_feedback(doc_id, signal, tombstone=tombstone, reason=reason)

            updated = conn.execute(
                (
                    "SELECT usage_score, signal_count, tombstoned, last_accessed FROM "
                    "doc_weights WHERE doc_id = ?"
                ),
                (doc_id,),
            ).fetchone()

            return {
                "doc_id": doc_id,
                "usage_score": updated[0],
                "signal_count": updated[1],
                "tombstoned": bool(updated[2]),
                "last_accessed": updated[3],
            }

    def _log_feedback(
        self, doc_id: int, signal: int, *, tombstone: bool | None, reason: str | None
    ) -> None:
        """Keep one feedback call, under the URI of the whole document.

        The URI of a segment can change with every edit of its document.
        """
        self._connection.execute(
            """
            INSERT INTO feedback_log
                (doc_id, uri, plugin, record_type, signal, tombstone, reason)
            SELECT d.id, COALESCE(p.uri, d.uri), d.plugin, d.record_type, ?, ?, ?
            FROM documents d
            LEFT JOIN documents p ON p.id = d.parent_id
            WHERE d.id = ?
            """,
            (signal, tombstone, reason or None, doc_id),
        )

    def read_feedback_log(self, uris: list[str], limit: int) -> list[FeedbackLogEntry]:
        """List the feedback given on a document and its segments, newest first.

        Feedback on a record that has been removed since is listed too.

        Args:
            uris: The URI of a document, or of a segment that it has now, in each
                spelling that it may be stored under.
            limit: The most entries to return.

        Returns:
            For each feedback call: ``doc_id``, ``uri`` (the whole document's),
            ``plugin``, ``record_type``, ``signal``, ``tombstone`` (None if the
            call didn't hide or show the record), ``reason`` (None if there was
            none) and ``created_at``.
        """

        spellings = ", ".join("?" for _ in uris)
        rows = self._connection.execute(
            f"""
            SELECT doc_id, uri, plugin, record_type, signal, tombstone, reason,
                   created_at
            FROM feedback_log
            WHERE uri IN ({spellings}) OR uri IN (
                SELECT p.uri
                FROM documents d
                JOIN documents p ON p.id = d.parent_id
                WHERE d.uri IN ({spellings})
            )
            ORDER BY id DESC
            LIMIT ?
            """,
            (*uris, *uris, limit),
        )
        return [
            {
                "doc_id": doc_id,
                "uri": document_uri,
                "plugin": plugin,
                "record_type": record_type,
                "signal": signal,
                "tombstone": None if tombstone is None else bool(tombstone),
                "reason": reason,
                "created_at": created_at,
            }
            for (
                doc_id,
                document_uri,
                plugin,
                record_type,
                signal,
                tombstone,
                reason,
                created_at,
            ) in rows
        ]

    def read_segment_feedback(
        self, uri: str, plugin: str, record_type: str
    ) -> list[SegmentFeedback]:
        """List a source's segments with their feedback, hidden ones included.

        For a plugin that is about to replace them; see :meth:`restore_feedback`.

        Args:
            uri: The URI of the parent document.
            plugin: The plugin that stored it.
            record_type: The record type of the parent document.

        Returns:
            Each segment's ``metadata`` and ``feedback``, in order. The feedback of
            a segment that was never rated or hidden is None.
        """

        rows = self._connection.execute(
            """
            SELECT s.id, s.metadata, w.usage_score, w.signal_count, w.tombstoned,
                   w.last_accessed
            FROM documents s
            JOIN documents p ON s.parent_id = p.id
            JOIN doc_weights w ON w.doc_id = s.id
            WHERE p.uri = ? AND p.plugin = ? AND p.record_type = ?
            ORDER BY s.id
            """,
            (uri, plugin, record_type),
        )
        return [
            {
                "metadata": json.loads(metadata) if metadata else {},
                "feedback": {
                    "doc_id": segment_id,
                    "usage_score": score,
                    "signal_count": signals,
                    "tombstoned": bool(hidden),
                    "last_accessed": last_accessed,
                }
                # Older versions stored ratings without counting them.
                if last_accessed
                else None,
            }
            for segment_id, metadata, score, signals, hidden, last_accessed in rows
        ]

    def restore_feedback(self, doc_id: int, feedback: RecordFeedback) -> None:
        """Give a record the feedback that :meth:`read_segment_feedback` returned.

        It replaces the record's starting score, which is already part of it. What
        was logged about the old record is from now on about this one.

        Raises:
            ValueError: No record with that id has a weight.
        """
        conn = self._connection

        with self.transaction():
            updated = conn.execute(
                """
                UPDATE doc_weights
                SET usage_score = :usage_score, signal_count = :signal_count,
                    tombstoned = :tombstoned, last_accessed = :last_accessed
                WHERE doc_id = :doc_id
                """,
                {**feedback, "doc_id": doc_id},
            )
            if not updated.rowcount:
                raise ValueError(f"No weight entry for doc_id={doc_id}")
            conn.execute(
                """
                UPDATE feedback_log
                SET (doc_id, uri) = (
                    SELECT d.id, COALESCE(p.uri, d.uri)
                    FROM documents d
                    LEFT JOIN documents p ON p.id = d.parent_id
                    WHERE d.id = ?
                )
                WHERE doc_id = ?
                """,
                (doc_id, feedback["doc_id"]),
            )

    def retrieve_by_vector_similarity(
        self,
        target_vector: Sequence[float],
        limit: int = 5,
        plugins: list[str] | None = None,
        record_types: list[str] | None = None,
        metadata_filters: MetadataFilters | None = None,
    ) -> list[SimilarityHit]:
        """Retrieves documents by KNN similarity with composite scoring.

        The nearest records that pass the filters are found first, a few times as
        many as asked for. Those are ranked by vector distance combined with
        usage-based weighting and time decay. Tombstoned documents are always
        excluded. When no weights exist, results are ranked by pure vector
        distance (equivalent to no weighting).

        metadata_filters: optional dict of key-value pairs. A record needs all
        of these fields, with values of the same type that are equal. NULL
        metadata rows are excluded when any filter is provided.

        Raises:
            ValueError: The limit is more than ``MAX_NEIGHBORS``.
        """
        conn = self._connection
        if limit > self.MAX_NEIGHBORS:
            raise ValueError(
                f"A search returns at most {self.MAX_NEIGHBORS} records, "
                f"so its limit can't be {limit}."
            )

        # Short-circuit: explicit empty list means "match nothing"
        if plugins is not None and len(plugins) == 0:
            return []
        if record_types is not None and len(record_types) == 0:
            return []

        fetch_k = min(limit * self.KNN_OVERFETCH_MULTIPLIER, self.MAX_NEIGHBORS)

        vec_bytes = struct.pack(f"{len(target_vector)}f", *target_vector)

        # Build the query with optional filters
        where_clauses = ["COALESCE(w.tombstoned, 0) = 0"]
        params: list[bytes | str | float] = [vec_bytes, fetch_k]

        if plugins is not None:
            placeholders = ",".join("?" for _ in plugins)
            where_clauses.append(f"d.plugin IN ({placeholders})")
            params.extend(plugins)

        if record_types is not None:
            placeholders = ",".join("?" for _ in record_types)
            where_clauses.append(f"d.record_type IN ({placeholders})")
            params.extend(record_types)

        for key, value in (metadata_filters or {}).items():
            condition, condition_params = _metadata_condition(key, value)
            where_clauses.append(condition)
            params.extend(condition_params)

        wi = self.WEIGHT_INFLUENCE
        query = f"""
            SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata, v.distance,
                   COALESCE(w.usage_score, 0.0) AS usage_score,
                   COALESCE(w.decay_half_life_days, 0) AS decay_half_life,
                   w.created_at,
                   (v.distance - COALESCE(w.usage_score, 0.0) * {wi}
                    * CASE
                        WHEN w.decay_half_life_days IS NOT NULL
                             AND w.decay_half_life_days > 0
                        THEN POWER(0.5,
                             (JULIANDAY('now')
                              - JULIANDAY(COALESCE(w.created_at, datetime('now'))))
                             / w.decay_half_life_days)
                        ELSE 1.0
                      END
                   ) AS final_rank,
                   d.parent_id
            FROM vec_documents v
            JOIN documents d ON v.id = d.id
            LEFT JOIN doc_weights w ON d.id = w.doc_id
            WHERE v.embedding MATCH ? AND k = ?
              AND v.id IN (
                  SELECT d.id
                  FROM documents d
                  LEFT JOIN doc_weights w ON d.id = w.doc_id
                  WHERE {" AND ".join(where_clauses)}
              )
            ORDER BY final_rank ASC
            LIMIT ?
        """
        params.append(limit)

        cursor = conn.execute(query, params)

        return [
            {
                "id": row[0],
                "uri": row[1],
                "plugin": row[2],
                "record_type": row[3],
                "metadata": json.loads(row[4]) if row[4] else {},
                "score": row[5],
                "usage_score": row[6],
                "final_rank": row[9],
                "parent_id": row[-1],
            }
            for row in cursor
        ]

    def retrieve_by_weight(
        self,
        limit: int = 5,
        plugins: list[str] | None = None,
        record_types: list[str] | None = None,
        metadata_filters: MetadataFilters | None = None,
    ) -> list[WeightHit]:
        """Retrieves documents ranked by composite weight score (no vector required).

        Results are ranked by usage_score * decay descending. Tombstoned
        documents are always excluded, and so are parents, which only hold their
        segments and have no weight of their own.

        metadata_filters: optional dict of key-value pairs. A record needs all
        of these fields, with values of the same type that are equal. NULL
        metadata rows are excluded when any filter is provided.
        """
        conn = self._connection

        # Short-circuit: explicit empty list means "match nothing"
        if plugins is not None and len(plugins) == 0:
            return []
        if record_types is not None and len(record_types) == 0:
            return []

        where_clauses = ["COALESCE(w.tombstoned, 0) = 0"]
        params: list[str | float] = []

        if plugins is not None:
            placeholders = ",".join("?" for _ in plugins)
            where_clauses.append(f"d.plugin IN ({placeholders})")
            params.extend(plugins)

        if record_types is not None:
            placeholders = ",".join("?" for _ in record_types)
            where_clauses.append(f"d.record_type IN ({placeholders})")
            params.extend(record_types)

        for key, value in (metadata_filters or {}).items():
            condition, condition_params = _metadata_condition(key, value)
            where_clauses.append(condition)
            params.extend(condition_params)

        where_sql = "WHERE " + " AND ".join(where_clauses)
        params.append(limit)

        query = f"""
            SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata,
                   w.usage_score,
                   (w.usage_score
                    * CASE
                        WHEN w.decay_half_life_days IS NOT NULL
                             AND w.decay_half_life_days > 0
                        THEN POWER(0.5,
                             (JULIANDAY('now')
                              - JULIANDAY(COALESCE(w.created_at, datetime('now'))))
                             / w.decay_half_life_days)
                        ELSE 1.0
                      END
                   ) AS weight_rank,
                   d.parent_id
            FROM documents d
            JOIN doc_weights w ON d.id = w.doc_id
            {where_sql}
            ORDER BY weight_rank DESC
            LIMIT ?
        """

        cursor = conn.execute(query, params)

        return [
            {
                "id": row[0],
                "uri": row[1],
                "plugin": row[2],
                "record_type": row[3],
                "metadata": json.loads(row[4]) if row[4] else {},
                "usage_score": row[5],
                "weight_rank": row[6],
                "parent_id": row[-1],
            }
            for row in cursor
        ]

    def keep_sent_text(
        self,
        uri: str,
        plugin: str,
        text: str | None,
        *,
        outdated: Mapping[str, str] | None = None,
    ) -> None:
        """Make a text the whole content of what a plugin stored under a URI.

        Each plugin that stored the text has a copy of its own, under ``SENT_TEXT``
        on the oldest document that it stored there, so that it stays when another
        plugin's documents are deleted. A plugin with a ``local_payload`` of its own
        gets none. Nothing changes if the plugin stored no document under the URI.

        Args:
            uri: The URI that was ingested.
            plugin: The plugin that ingested it.
            text: The text that was sent in, or None if the plugin read the
                content from its source.
            outdated: The copies of an earlier text that are removed, by the plugin
                that has them. By default, that is every other text.
        """
        conn = self._connection

        if text is None and not self.read_sent_texts(uri):
            return  # Most sources: nothing to remove, so no write lock to wait for.
        with self.transaction():
            # Left to itself, SQLite reads every row of the plugin.
            stored = conn.execute(
                "SELECT id, json_type(metadata, '$.local_payload') IS 'text' "
                "FROM documents INDEXED BY idx_documents_uri_plugin_record_type "
                "WHERE uri = ? AND plugin = ? AND parent_id IS NULL "
                "ORDER BY id",
                (uri, plugin),
            ).fetchall()
            if not stored:
                return
            for owner, kept in self.read_sent_texts(uri).items():
                is_outdated = outdated is None or outdated.get(owner) == kept
                if kept != text and (owner == plugin or is_outdated):
                    conn.execute(
                        "UPDATE documents SET metadata = json_remove(metadata, ?1) "
                        "WHERE uri = ?2 AND plugin = ?3 "
                        "AND json_type(metadata, ?1) IS NOT NULL",
                        (f"$.{SENT_TEXT}", uri, owner),
                    )
            plugin_keeps_its_own = any(has_payload for _, has_payload in stored)
            if text is None or plugin_keeps_its_own:
                return
            conn.execute(
                "UPDATE documents "
                "SET metadata = json_set(COALESCE(metadata, '{}'), ?, ?) "
                "WHERE id = ?",
                (f"$.{SENT_TEXT}", text, stored[0][0]),
            )

    def move_sent_text(self, uri: str, plugin: str, text: str) -> None:
        """Keep a text on another document of a plugin, as the one that held it is gone.

        Nothing changes if the plugin has no document left under the URI, or if it
        has a copy of a text there by now.

        Args:
            uri: The URI that the text was sent in for.
            plugin: The plugin whose document held the text.
            text: The text.
        """
        with self.transaction():
            if plugin not in self.read_sent_texts(uri):
                self.keep_sent_text(uri, plugin, text, outdated={})

    def read_sent_texts(self, uri: str) -> dict[str, str]:
        """Return the texts that were sent in for a URI, by the plugin that has a copy.

        Plugins only have different ones if they were at work at different times.
        """
        # Each store of a plugin asks this, so rows are only parsed if they need to be.
        rows = self._connection.execute(
            "SELECT plugin, json_extract(metadata, ?1) FROM documents "
            "WHERE uri = ?2 AND instr(metadata, ?3) "
            "AND json_extract(metadata, ?1) IS NOT NULL",
            (f"$.{SENT_TEXT}", uri, SENT_TEXT),
        )
        return dict(rows.fetchall())

    def find_root_documents(self, uri: str) -> list[int]:
        """Return the ids of the documents stored under a URI, oldest first.

        A segment's URI finds the document that the segment belongs to.
        """

        rows = self._connection.execute(
            "SELECT DISTINCT COALESCE(parent_id, id) AS root_id "
            "FROM documents WHERE uri = ? ORDER BY root_id",
            (uri,),
        )
        return [row[0] for row in rows]

    def get_document_with_segments(self, doc_id: int) -> DocumentWithSegments:
        """Return a parent document with all its non-tombstoned child segments.

        If doc_id is a parent (has children), returns parent metadata + children.
        If doc_id is a segment (has parent_id), resolves root and returns siblings.
        If doc_id is standalone (no parent, no children), its segments are empty.
        The parent is returned even if it is tombstoned, and says so.

        Raises ValueError if doc_id does not exist.
        """
        conn = self._connection

        select_row = """
            SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata, d.parent_id,
                   COALESCE(w.tombstoned, 0)
            FROM documents d
            LEFT JOIN doc_weights w ON d.id = w.doc_id
            WHERE d.id = ?
        """

        # Step 1: Fetch the requested document row
        row = conn.execute(
            select_row,
            (doc_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"No document with id={doc_id}")

        fetched_parent_id = row[5]

        # Step 2: Determine the root document id
        root_id = doc_id if fetched_parent_id is None else fetched_parent_id

        # Step 3: Fetch the root document row, unless it is the one from step 1
        if root_id == doc_id:
            root_row = row
        else:
            root_row = conn.execute(
                select_row,
                (root_id,),
            ).fetchone()
            if root_row is None:
                raise ValueError(f"No document with id={root_id}")

        # Step 4: Fetch non-tombstoned children of root
        children_cursor = conn.execute(
            """
            SELECT d.id, d.uri, d.record_type, d.metadata,
                   COALESCE(w.usage_score, 0.0) AS usage_score
            FROM documents d
            LEFT JOIN doc_weights w ON d.id = w.doc_id
            WHERE d.parent_id = ?
              AND COALESCE(w.tombstoned, 0) = 0
            ORDER BY d.id
            """,
            (root_id,),
        )
        children = children_cursor.fetchall()

        segments: list[Segment] = [
            {
                "id": c[0],
                "uri": c[1],
                "record_type": c[2],
                "metadata": json.loads(c[3]) if c[3] else {},
                "usage_score": c[4],
            }
            for c in children
        ]

        # Step 5: Compute aggregate score
        if segments:
            aggregate_score = sum(s["usage_score"] for s in segments) / len(segments)
        else:
            aggregate_score = None

        segment_count = len(segments)

        parent: ParentDocument = {
            "id": root_row[0],
            "uri": root_row[1],
            "plugin": root_row[2],
            "record_type": root_row[3],
            "metadata": json.loads(root_row[4]) if root_row[4] else {},
            "aggregate_score": aggregate_score,
            "segment_count": segment_count,
            "tombstoned": bool(root_row[6]),
        }

        return {"parent": parent, "segments": segments}

    def get_parent_aggregate_score(self, parent_id: int) -> AggregateScore:
        """Compute aggregate score for a parent from its children's weights.

        Returns:
            {
                "parent_id": 42,
                "aggregate_score": 2.8,   # None if no non-tombstoned children
                "segment_count": 5,       # 0 if no non-tombstoned children
                "min_score": -1.0,        # None if no non-tombstoned children
                "max_score": 4.5,         # None if no non-tombstoned children
            }
        """

        row = self._connection.execute(
            """
            SELECT
                COUNT(s.id) AS segment_count,
                AVG(w.usage_score) AS aggregate_score,
                MIN(w.usage_score) AS min_score,
                MAX(w.usage_score) AS max_score
            FROM documents s
            JOIN doc_weights w ON s.id = w.doc_id
            WHERE s.parent_id = ?
              AND COALESCE(w.tombstoned, 0) = 0
            """,
            (parent_id,),
        ).fetchone()

        segment_count = row[0] if row[0] is not None else 0
        aggregate_score = row[1]
        min_score = row[2]
        max_score = row[3]

        return {
            "parent_id": parent_id,
            "aggregate_score": aggregate_score,
            "segment_count": segment_count,
            "min_score": min_score,
            "max_score": max_score,
        }

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None
