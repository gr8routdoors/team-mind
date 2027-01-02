"""Keeps the texts that were sent in, among the metadata of the documents.

Each plugin that stored a text has a copy of its own, on the oldest document that it
stored under the URI. So the copy stays when another plugin's documents are deleted. A
plugin with a ``local_payload`` of its own gets none.
"""

import json
import sqlite3
from typing import NamedTuple

from team_mind_mcp.storage.records import SENT_TEXT, RecordId, SentText

_AT_SENT_TEXT = f"$.{SENT_TEXT}"


def read_copies(connection: sqlite3.Connection, uri: str) -> dict[str, str]:
    """The texts that were sent in for a URI, by the plugin that has a copy."""
    # Each save of a plugin asks this, so rows are only parsed if they need to be.
    rows = connection.execute(
        "SELECT plugin, json_extract(metadata, ?1) FROM documents "
        "WHERE uri = ?2 AND instr(metadata, ?3) "
        "AND json_extract(metadata, ?1) IS NOT NULL",
        (_AT_SENT_TEXT, uri, SENT_TEXT),
    )
    return dict(rows.fetchall())


def read_held_by(connection: sqlite3.Connection, doc_id: RecordId) -> str | None:
    """The text that is kept on a document, if there is one."""
    [text] = connection.execute(
        "SELECT json_extract(metadata, ?) FROM documents WHERE id = ?",
        (_AT_SENT_TEXT, doc_id),
    ).fetchone()
    return text


def are_places_of(
    connection: sqlite3.Connection, doc_ids: list[RecordId], sent: SentText | None
) -> bool:
    """Tell whether it matters to a text that some documents go or become segments.

    An earlier text ends with the document that it is kept on. A new one may also get
    its place when a document goes that has a ``local_payload``.
    """
    if sent is None:
        return False
    stored = connection.execute(
        "SELECT json_extract(metadata, ?) IS NOT NULL, "
        "json_type(metadata, '$.local_payload') IS 'text' "
        "FROM documents WHERE id IN (SELECT value FROM json_each(?)) "
        "AND parent_id IS NULL",
        (_AT_SENT_TEXT, json.dumps(doc_ids)),
    )
    return any(
        has_a_copy or (has_local_payload and sent.text is not None)
        for has_a_copy, has_local_payload in stored
    )


def put_back(
    connection: sqlite3.Connection, uri: str, plugin: str, text: str | None
) -> None:
    """Keep a text on another document of a plugin, if the one that held it is gone."""
    if text is None or plugin in read_copies(connection, uri):
        return
    place = _find_place(connection, uri, plugin)
    if place and not place.has_local_payload:
        _add_copy(connection, place.doc_id, text)


# --- Changing what is kept ---


class Changes(NamedTuple):
    """What has to change for a text to be the one that is kept.

    ``outdated`` has the plugins whose copy goes. ``added`` is the new text for the
    document ``doc_id``, if it needs one.
    """

    outdated: list[str]
    doc_id: RecordId
    added: str | None


def find_changes(
    connection: sqlite3.Connection,
    uri: str,
    plugin: str,
    sent: SentText,
    *,
    over_a_newer_one: bool,
) -> Changes | None:
    """Tell what has to change so that a plugin has the text that goes with its records.

    Args:
        connection: The database.
        uri: The URI that was ingested.
        plugin: The plugin that ingested it.
        sent: The text, and the earlier copies that it replaces.
        over_a_newer_one: Whether the plugin's own copy is replaced even if it isn't
            one of those.

    Returns:
        None if there is nothing to change, as when the plugin has no document there.
    """
    place = _find_place(connection, uri, plugin)
    if place is None:
        return None
    copies = read_copies(connection, uri)
    own = copies.get(plugin)
    is_newer = own is not None and own != sent.replaces.get(plugin)
    text = own if is_newer and not over_a_newer_one else sent.text
    outdated = [
        owner
        for owner, copy in copies.items()
        if copy != text and (owner == plugin or copy == sent.replaces.get(owner))
    ]
    added = None if own == text or place.has_local_payload else text
    if not outdated and added is None:
        return None
    return Changes(outdated, place.doc_id, added)


def make(connection: sqlite3.Connection, uri: str, changes: Changes) -> None:
    """Make the changes, inside the caller's transaction."""
    connection.executemany(
        "UPDATE documents SET metadata = json_remove(metadata, ?1) "
        "WHERE uri = ?2 AND plugin = ?3 AND json_type(metadata, ?1) IS NOT NULL",
        [(_AT_SENT_TEXT, uri, owner) for owner in changes.outdated],
    )
    if changes.added is not None:
        _add_copy(connection, changes.doc_id, changes.added)


def _add_copy(connection: sqlite3.Connection, doc_id: RecordId, text: str) -> None:
    connection.execute(
        "UPDATE documents SET metadata = json_set(COALESCE(metadata, '{}'), ?, ?) "
        "WHERE id = ?",
        (_AT_SENT_TEXT, text, doc_id),
    )


class _Place(NamedTuple):
    """The oldest document of a plugin under a URI, which is where its text goes.

    ``has_local_payload`` is whether one of the plugin's documents there has a text of
    its own, so that it needs none. That is never so for a segment, whose
    ``local_payload`` is only a part.
    """

    doc_id: RecordId
    has_local_payload: bool


def _find_place(connection: sqlite3.Connection, uri: str, plugin: str) -> _Place | None:
    # Left to itself, SQLite reads every row of the plugin.
    stored = connection.execute(
        "SELECT id, json_type(metadata, '$.local_payload') IS 'text' "
        "FROM documents INDEXED BY idx_documents_uri_plugin_record_type "
        "WHERE uri = ? AND plugin = ? AND parent_id IS NULL "
        "ORDER BY id",
        (uri, plugin),
    ).fetchall()
    if not stored:
        return None
    [(oldest, _), *_] = stored
    return _Place(oldest, any(has_payload for _, has_payload in stored))
