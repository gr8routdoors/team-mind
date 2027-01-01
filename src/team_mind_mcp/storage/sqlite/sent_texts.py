"""Keeps the texts that were sent in, among the metadata of the documents.

Each plugin that stored a text has a copy of its own, on the oldest document that it
stored under the URI.
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

from team_mind_mcp.storage.records import SENT_TEXT

_AT_SENT_TEXT = f"$.{SENT_TEXT}"


@dataclass(frozen=True)
class Holder:
    """A document that can hold a text.

    ``has_local_payload`` says that its plugin keeps the text itself. That is never so
    for a segment, whose ``local_payload`` is only a part.
    """

    uri: str
    plugin: str
    is_segment: bool
    text: str | None
    has_local_payload: bool


def read_holder(connection: sqlite3.Connection, doc_id: int) -> Holder:
    """Read what a document holds.

    Raises:
        ValueError: There is no such document.
    """
    found = connection.execute(
        "SELECT uri, plugin, parent_id, json_extract(metadata, ?), "
        "parent_id IS NULL AND json_type(metadata, '$.local_payload') IS 'text' "
        "FROM documents WHERE id = ?",
        (_AT_SENT_TEXT, doc_id),
    ).fetchone()
    if found is None:
        raise ValueError(f"No document with id={doc_id}")
    uri, plugin, parent_id, text, has_local_payload = found
    return Holder(uri, plugin, parent_id is not None, text, bool(has_local_payload))


def read_copies(connection: sqlite3.Connection, uri: str) -> dict[str, str]:
    """The texts that were sent in for a URI, by the plugin that has a copy."""
    # Each store of a plugin asks this, so rows are only parsed if they need to be.
    rows = connection.execute(
        "SELECT plugin, json_extract(metadata, ?1) FROM documents "
        "WHERE uri = ?2 AND instr(metadata, ?3) "
        "AND json_extract(metadata, ?1) IS NOT NULL",
        (_AT_SENT_TEXT, uri, SENT_TEXT),
    )
    return dict(rows.fetchall())


def keep(
    connection: sqlite3.Connection,
    uri: str,
    plugin: str,
    text: str | None,
    outdated: Mapping[str, str] | None,
) -> None:
    """Make a text the whole content of what a plugin stored under a URI.

    See ``StorageAdapter.keep_sent_text``. The caller has a transaction open.
    """
    # Left to itself, SQLite reads every row of the plugin.
    stored = connection.execute(
        "SELECT id, json_type(metadata, '$.local_payload') IS 'text' "
        "FROM documents INDEXED BY idx_documents_uri_plugin_record_type "
        "WHERE uri = ? AND plugin = ? AND parent_id IS NULL "
        "ORDER BY id",
        (uri, plugin),
    ).fetchall()
    if not stored:
        return
    for owner, copy in read_copies(connection, uri).items():
        is_outdated = outdated is None or outdated.get(owner) == copy
        if copy != text and (owner == plugin or is_outdated):
            _remove_copy(connection, uri, owner)
    has_local_payload = any(is_payload for _, is_payload in stored)
    if text is not None and not has_local_payload:
        [(oldest, _), *_] = stored
        connection.execute(
            "UPDATE documents "
            "SET metadata = json_set(COALESCE(metadata, '{}'), ?, ?) "
            "WHERE id = ?",
            (_AT_SENT_TEXT, text, oldest),
        )


def _remove_copy(connection: sqlite3.Connection, uri: str, plugin: str) -> None:
    connection.execute(
        "UPDATE documents SET metadata = json_remove(metadata, ?1) "
        "WHERE uri = ?2 AND plugin = ?3 AND json_type(metadata, ?1) IS NOT NULL",
        (_AT_SENT_TEXT, uri, plugin),
    )
