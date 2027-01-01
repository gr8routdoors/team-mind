"""Opens a database file, creates its tables, and brings an older one up to date."""

import sqlite3

from team_mind_mcp.storage.sqlite import vectors

# Another program, such as the command line, may be writing a large document.
_SECONDS_TO_WAIT_FOR_LOCK = 10

_DOCUMENTS = """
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
"""

# The columns that the table didn't have at first.
_LATER_DOCUMENT_COLUMNS = {
    "plugin": "TEXT NOT NULL DEFAULT ''",
    "record_type": "TEXT NOT NULL DEFAULT ''",
    "content_hash": "TEXT",
    "plugin_version": "TEXT DEFAULT '0.0.0'",
    "semantic_type": "TEXT NOT NULL DEFAULT ''",
    "media_type": "TEXT NOT NULL DEFAULT ''",
    "parent_id": "INTEGER REFERENCES documents(id)",
}

_DOCUMENT_INDEXES = {
    "idx_documents_plugin": "plugin",
    "idx_documents_record_type": "record_type",
    "idx_documents_plugin_record_type": "plugin, record_type",
    "idx_documents_uri_plugin_record_type": "uri, plugin, record_type",
    "idx_documents_semantic_type": "semantic_type",
    "idx_documents_parent_id": "parent_id",
}

# The indexes from when ``record_type`` was called ``doctype``.
_OLD_DOCUMENT_INDEXES = (
    "idx_documents_doctype",
    "idx_documents_plugin_doctype",
    "idx_documents_uri_plugin_doctype",
)

_WEIGHTS = """
    CREATE TABLE IF NOT EXISTS doc_weights (
        doc_id INTEGER PRIMARY KEY REFERENCES documents(id),
        usage_score REAL DEFAULT 0.0,
        signal_count INTEGER DEFAULT 0,
        last_accessed TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        tombstoned INTEGER DEFAULT 0,
        decay_half_life_days REAL
    )
"""

_LATER_WEIGHT_COLUMNS = {"signal_count": "INTEGER DEFAULT 0"}

_WEIGHT_INDEXES = {"idx_doc_weights_tombstoned": "tombstoned"}

# No reference to documents: an entry outlives the record it is about.
_FEEDBACK_LOG = """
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
"""

_FEEDBACK_LOG_INDEXES = {
    "idx_feedback_log_doc_id": "doc_id",
    "idx_feedback_log_uri": "uri",
}


def connect(path: str) -> sqlite3.Connection:
    """Open a database file, and create it if it doesn't exist.

    Raises:
        RuntimeError: The extension for vectors can't be loaded.
    """
    connection = sqlite3.connect(path, timeout=_SECONDS_TO_WAIT_FOR_LOCK)
    try:
        # Otherwise a transaction that outgrows SQLite's cache locks out every other
        # program that wants to read, until it ends.
        connection.execute("PRAGMA cache_spill = OFF")
        vectors.load_extension(connection)
    except Exception:
        connection.close()
        raise
    return connection


def create_tables(connection: sqlite3.Connection) -> None:
    """Create the tables that are missing, and bring older ones up to date."""
    with connection:
        connection.execute(_DOCUMENTS)
        _rename_doctype(connection)
        _add_columns(connection, "documents", _LATER_DOCUMENT_COLUMNS)
        _add_indexes(connection, "documents", _DOCUMENT_INDEXES)

        vectors.create_table(connection)

        connection.execute(_WEIGHTS)
        _add_columns(connection, "doc_weights", _LATER_WEIGHT_COLUMNS)
        _add_indexes(connection, "doc_weights", _WEIGHT_INDEXES)

        connection.execute(_FEEDBACK_LOG)
        _add_indexes(connection, "feedback_log", _FEEDBACK_LOG_INDEXES)

        # Looking first saves an up-to-date file from waiting for another program.
        if vectors.are_outdated(connection) and not vectors.count(connection):
            vectors.mark_current(connection)


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    """The names of a table's columns."""
    return {name for _, name, *_ in connection.execute(f"PRAGMA table_info({table})")}


def _rename_doctype(connection: sqlite3.Connection) -> None:
    """Give ``record_type`` its name in a file that still calls it ``doctype``."""
    if "doctype" in _columns(connection, "documents"):
        connection.execute("ALTER TABLE documents RENAME COLUMN doctype TO record_type")
        for index in _OLD_DOCUMENT_INDEXES:
            connection.execute(f"DROP INDEX IF EXISTS {index}")


def _add_columns(
    connection: sqlite3.Connection, table: str, later_columns: dict[str, str]
) -> None:
    """Add the columns that a table from an older version doesn't have."""
    present = _columns(connection, table)
    for name, definition in later_columns.items():
        if name not in present:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _add_indexes(
    connection: sqlite3.Connection, table: str, indexes: dict[str, str]
) -> None:
    """Add the indexes that a table doesn't have yet."""
    for name, columns in indexes.items():
        connection.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table}({columns})")
