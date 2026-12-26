"""Keeps a text that was sent in together with the record that was made from it.

A caller may hold the only other copy of such a text. While a plugin works on it, the
same address can be ingested again, by this server or another program. So the text is
stored in each transaction in which the plugin stores its record. That way the two
match, whichever ingest ends first.
"""

from collections.abc import Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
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
        # The text kept under each URI when the plugin started, or last stored it
        self._kept = {uri: storage.read_sent_text(uri) for uri in uris}
        # Every document that the plugin stored, with its URI
        self._stored: list[tuple[str, int]] = []
        self._has_ended = False

    def add_document(
        self, storage: "StorageAdapter", uri: str, plugin: str, doc_id: int
    ) -> None:
        """Note that a document is being stored, inside the storage's transaction."""
        if self._has_ended or storage is not self._storage or plugin != self._plugin:
            return
        if uri not in self._kept:
            return
        self._stored.append((uri, doc_id))
        kept = storage.read_sent_text(uri)
        if uri not in self._texts:
            self._kept[uri] = kept
        elif kept != self._texts[uri]:
            storage.keep_sent_text(uri, plugin, self._texts[uri])

    @contextmanager
    def forgetting_what_is_undone(self) -> Iterator[None]:
        """Take the documents back that were noted in a transaction that failed."""
        count = len(self._stored)
        try:
            yield
        except BaseException:
            del self._stored[count:]
            raise

    def finish(self, reported: set[str], failures: Mapping[str, str]) -> None:
        """Settle which text is kept, after the plugin is done.

        A text sent in earlier is dropped once the plugin reports that it stored the
        URI's content from the source. No report can mean that the source couldn't be
        read, and then the text may be the only copy. A text that another ingest
        stored meanwhile belongs to its record, so it stays.

        Args:
            reported: The URIs that the plugin says it stored.
            failures: The URIs that it couldn't store.
        """
        stored = self._end()
        for uri, before in self._kept.items():
            text = self._texts.get(uri)
            if uri in failures or (text is None and uri not in reported):
                continue
            if text is not None and uri in stored:
                continue
            if text == before:
                continue  # Nothing to change, so other programs needn't wait.
            with self._storage.transaction():
                if self._storage.read_sent_text(uri) == before:
                    self._storage.keep_sent_text(uri, self._plugin, text)

    def fail(self) -> None:
        """Keep the texts with whatever was stored before the plugin raised.

        Where it stored nothing, an earlier text still fits what is there, and stays.
        """
        stored = self._end()
        for uri, text in self._texts.items():
            if uri not in stored:
                self._storage.keep_sent_text(uri, self._plugin, text, replace=False)

    def _end(self) -> dict[str, int]:
        """Return the last document that was stored under each URI.

        A text can have been kept with an older document that the plugin removed
        since. It is put back here.
        """
        self._has_ended = True
        stored = dict(self._stored)
        for uri, doc_id in stored.items():
            if uri not in self._texts or self._storage.read_sent_text(uri) is not None:
                continue
            if self._storage.has_document(doc_id):
                self._storage.keep_sent_text(uri, self._plugin, self._texts[uri])
        return stored


_current: ContextVar[Ingest | None] = ContextVar("current_ingest", default=None)


def note_stored(storage: "StorageAdapter", uri: str, plugin: str, doc_id: int) -> None:
    """Tell the ingest that is running, if any, that a document is being stored."""
    ingest = _current.get()
    if ingest is not None:
        ingest.add_document(storage, uri, plugin, doc_id)


def forgetting_what_is_undone() -> AbstractContextManager[None]:
    """Make the ingest that is running forget what a failed transaction stored."""
    ingest = _current.get()
    return nullcontext() if ingest is None else ingest.forgetting_what_is_undone()


@contextmanager
def ingesting(ingest: Ingest) -> Iterator[None]:
    """Let an ingest hear of each document that is stored in the block."""
    token = _current.set(ingest)
    try:
        yield
    finally:
        _current.reset(token)
