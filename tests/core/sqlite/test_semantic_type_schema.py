"""
SPEC-008 / STORY-001: Semantic Type and Media Type Schema

The plugins' types are in the ``system.sqlite`` of all tenants (SPEC-010 / STORY-001).
"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from looking_inside import open_file, read_records, run_sql
from stored import save_record

from team_mind_mcp.storage import PluginRecord
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage


@pytest.mark.parametrize("column", ["semantic_type", "media_type"])
def test_a_record_has_a_semantic_type_and_a_media_type(
    records: SqliteRecordStore, column: str
) -> None:
    """
    AC-001: Documents Table Has semantic_type Column
    AC-002: Documents Table Has media_type Column
    """
    found = run_sql(
        records,
        "SELECT type, dflt_value FROM pragma_table_info('documents') WHERE name = ?",
        column,
    )
    assert found == [("TEXT", "''")]


def test_there_is_an_index_on_the_semantic_type(records: SqliteRecordStore) -> None:
    """AC-003: Index on semantic_type"""
    indexed = run_sql(
        records, "SELECT name FROM pragma_index_info('idx_documents_semantic_type')"
    )
    assert indexed == [("semantic_type",)]


async def test_records_from_before_the_two_types_are_kept(tmp_path: Path) -> None:
    """AC-004: Migration Applies Cleanly to Existing Data"""
    # Given a database from before both columns, with a record
    database = tmp_path / "old.sqlite"
    with closing(sqlite3.connect(database)) as old, old:
        old.execute("""
            CREATE TABLE documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uri TEXT NOT NULL,
                plugin TEXT NOT NULL DEFAULT '',
                doctype TEXT NOT NULL DEFAULT '',
                metadata JSON,
                content_hash TEXT,
                plugin_version TEXT DEFAULT '0.0.0'
            )
        """)
        old.execute(
            "INSERT INTO documents "
            "(uri, plugin, doctype, metadata, content_hash, plugin_version) "
            "VALUES ('note://1', 'notes', 'note', '{\"text\": \"a\"}', 'h1', '1.0.0')"
        )

    # When it is opened, and another record is saved
    with open_file(str(database)) as records:
        await save_record(records, "note://2")
        kept, new = read_records(records)

    # Then the old one is as it was, and has neither type, like the new one
    assert (kept.uri, kept.plugin, kept.record_type) == ("note://1", "notes", "note")
    assert (kept.content_hash, kept.plugin_version) == ("h1", "1.0.0")
    assert kept.metadata == {"text": "a"}
    for record in (kept, new):
        assert (record.semantic_type, record.media_type) == ("", "")


async def test_plugins_from_before_their_types_are_kept(tmp_path: Path) -> None:
    """STORY-003: semantic_types and supported_media_types on registered_plugins"""
    # Given a system database from before both columns, with a plugin
    with closing(sqlite3.connect(tmp_path / "system.sqlite")) as old, old:
        old.execute("""
            CREATE TABLE registered_plugins (
                plugin_name TEXT PRIMARY KEY,
                plugin_type TEXT NOT NULL,
                module_path TEXT NOT NULL,
                config JSON,
                event_filter JSON,
                enabled INTEGER DEFAULT 1,
                registered_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        old.execute(
            "INSERT INTO registered_plugins (plugin_name, plugin_type, module_path) "
            "VALUES ('old', 'ingest_processor', 'plugins.Old')"
        )

    # When it is opened, twice, and a plugin with types is added
    for _ in range(2):
        storage = SqliteStorage(str(tmp_path))
        await storage.open()
        await storage.save_plugin(
            PluginRecord(
                name="new",
                plugin_type="ingest_processor",
                module_path="plugins.New",
                semantic_types=["designs"],
                supported_media_types=["text/plain"],
            )
        )
        types = {
            plugin.name: (
                plugin.module_path,
                plugin.semantic_types,
                plugin.supported_media_types,
            )
            for plugin in await storage.enabled_plugins()
        }
        await storage.close()

        # Then the old one is still there without types, and the new one has its own
        assert types == {
            "old": ("plugins.Old", None, None),
            "new": ("plugins.New", ["designs"], ["text/plain"]),
        }

    # And each list is stored as JSON
    with closing(sqlite3.connect(tmp_path / "system.sqlite")) as database:
        stored = database.execute(
            "SELECT semantic_types, supported_media_types FROM registered_plugins "
            "WHERE plugin_name = 'new'"
        ).fetchall()
    assert stored == [('["designs"]', '["text/plain"]')]
