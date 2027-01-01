"""Keeps a text that was sent in together with the record that was made from it.

A caller may hold the only other copy of such a text. While a plugin works on it, the
same address can be ingested again, by this server or another program. So the text is
stored in each transaction in which the plugin stores its record. That way the two
match, whichever ingest ends first.
"""

from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from team_mind_mcp.storage import StorageAdapter


class Ingest:
    """The part of one plugin in an ingest, and what it has stored so far."""

    def __init__(
        self,
        storage: "StorageAdapter",
        plugin: str,
        uris: Iterable[str],
        texts: Mapping[str, str],
    ) -> None:
        """Start before the plugin does.

        Args:
            storage: Where the plugin stores its records.
            plugin: The plugin's name.
            uris: All URIs that it is given.
            texts: The texts that were sent in, by URI. The plugin reads the others
                from their source.
        """
        self._storage = storage
        self._plugin = plugin
        self._texts = texts
        # The copies under each URI, by plugin, when this one started. Its own is as
        # it was when it last stored the URI's content from the source.
        self._kept = {uri: storage.read_sent_texts(uri) for uri in uris}
        self._stored: set[str] = set()
        # A task that the plugin started for this ingest can serve a later one too.
        self.has_ended = False

    def add_document(self, storage: "StorageAdapter", uri: str, plugin: str) -> None:
        """Keep the text with a document that is being stored, in its transaction."""
        if not self._covers(storage, uri, plugin):
            return
        self._stored.add(uri)
        copies = storage.read_sent_texts(uri)
        if uri in self._texts:
            self._keep(uri, self._texts[uri], copies)
        elif plugin in copies:
            self._kept[uri][plugin] = copies[plugin]

    def _keep(self, uri: str, text: str | None, copies: Mapping[str, str]) -> None:
        """Keep a text in place of the earlier ones, given the copies that there are."""
        before = self._kept[uri]
        is_outdated = any(
            before.get(owner) == copy != text for owner, copy in copies.items()
        )
        # If nothing is to change, other programs needn't wait.
        if is_outdated or copies.get(self._plugin) != text:
            self._storage.keep_sent_text(uri, self._plugin, text, outdated=before)

    def move_text(
        self, storage: "StorageAdapter", uri: str, plugin: str, text: str | None
    ) -> None:
        """Move a text to a document that the plugin has left, as its holder is gone.

        A plugin can delete a helper record, or add its new record before it deletes
        the old one. An outdated text is not moved.

        Args:
            storage: Where the document was.
            uri: Its URI.
            plugin: The plugin that stored it.
            text: The text that was sent in, or None if the document had a
                ``local_payload`` of its own instead.
        """
        if not self._covers(storage, uri, plugin):
            return
        if text is None and uri in self._stored:
            text = self._texts.get(uri)
        if text is not None and not self.replaces(storage, uri, plugin, text):
            storage.move_sent_text(uri, plugin, text)

    def replaces(
        self, storage: "StorageAdapter", uri: str, plugin: str, text: str
    ) -> bool:
        """Tell whether what the plugin reads from the source replaces a text.

        That is so if the text was kept before. A record that is made from the source
        would otherwise seem to be made from the text.
        """
        reads_the_source = uri not in self._texts
        is_covered = self._covers(storage, uri, plugin)
        if not is_covered or not reads_the_source:
            return False
        return text == self._kept[uri].get(plugin)

    def _covers(self, storage: "StorageAdapter", uri: str, plugin: str) -> bool:
        is_the_same_plugin = storage is self._storage and plugin == self._plugin
        return not self.has_ended and is_the_same_plugin and uri in self._kept

    def finish(self, reported: set[str], failures: Mapping[str, str]) -> None:
        """Settle which text is kept, after the plugin is done.

        A text sent in earlier is dropped once the plugin reports that it stored the
        URI's content from the source. No report can mean that the source couldn't be
        read, and then the text may be the only copy. A text that was sent in now is
        also kept if the plugin skipped it, because it had stored the same before.
        A copy that another ingest has added meanwhile belongs to its record, and stays.

        Args:
            reported: The URIs that the plugin says it stored.
            failures: The URIs that it couldn't store.
        """
        for uri, before in self._kept.items():
            text = self._texts.get(uri)
            if uri in failures or (text is None and uri not in reported):
                continue
            if text is not None and uri in self._stored:
                continue  # Done, together with the record.
            copies = self._storage.read_sent_texts(uri)
            if copies.get(self._plugin) == text and {*copies.values()} <= {text}:
                continue  # Nothing to change, so other programs needn't wait.
            with self._storage.transaction():
                copies = self._storage.read_sent_texts(uri)
                own = copies.get(self._plugin)
                is_newer = own is not None and own != before.get(self._plugin)
                self._keep(uri, own if is_newer else text, copies)


_current: ContextVar[Ingest | None] = ContextVar("current_ingest", default=None)


def note_stored(storage: "StorageAdapter", uri: str, plugin: str) -> None:
    """Tell the ingest that is running, if any, that a document is being stored."""
    ingest = _current.get()
    if ingest is not None:
        ingest.add_document(storage, uri, plugin)


def note_removed(
    storage: "StorageAdapter", uri: str, plugin: str, text: str | None
) -> None:
    """Tell the ingest that is running, if any, that a document with a text is gone."""
    ingest = _current.get()
    if ingest is not None:
        ingest.move_text(storage, uri, plugin, text)


def is_outdated(storage: "StorageAdapter", uri: str, plugin: str, text: str) -> bool:
    """Tell whether the ingest that is running, if any, replaces a text."""
    ingest = _current.get()
    return ingest is not None and ingest.replaces(storage, uri, plugin, text)


@contextmanager
def ingesting(ingest: Ingest) -> Generator[None]:
    """Let an ingest hear of each document that is stored in the block."""
    token = _current.set(ingest)
    try:
        yield
    finally:
        _current.reset(token)
        ingest.has_ended = True
