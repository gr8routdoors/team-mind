"""Keeps a text that was sent in together with the record that was made from it.

A caller may hold the only other copy of such a text. While a plugin works on it, the
same address can be ingested again, by this server or another program. So the text goes
along with each write in which the plugin stores its record. That way the two match,
whichever ingest ends first.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from team_mind_mcp.storage import (
    RecordDraft,
    RecordKey,
    RecordStore,
    RecordStoreWrapper,
    Revision,
    SavedRecord,
    SavedSource,
    SentText,
    SourceDraft,
)


@dataclass
class _Item:
    """One URI that a plugin is given, and what it has stored there so far.

    Attributes:
        plugin: The plugin's name.
        text: The text that was sent in, or None if the plugin reads the source.
        earlier: The copies of an earlier text, by plugin, when the ingest started. The
            plugin's own is as it was when it last stored the content of the source.
        saved_types: The types of the records that the plugin has saved.
        has_no_place: Whether the text wasn't kept with the last of them, as the plugin
            has a ``local_payload`` of its own there.
    """

    plugin: str
    text: str | None
    earlier: dict[str, str]
    saved_types: set[str] = field(default_factory=set[str])
    has_no_place: bool = False

    def sent_with_a_record(self) -> SentText | None:
        """What goes along when the plugin saves a record.

        A plugin that reads the source may yet fail, and then an earlier text can be
        the only copy. So that one is left alone for now.
        """
        return None if self.text is None else self.sent()

    def sent_with_the_end_of(self, record_type: str) -> SentText | None:
        """What goes along when a record is deleted, or becomes a part of another.

        If that was the one with a ``local_payload``, there may be a place for the text
        now. And if the plugin has made a new record from the source, an earlier text
        ends with the old record. It would seem to belong to the new one otherwise.
        """
        if self.text is not None:
            return self.sent() if self.has_no_place else None
        own = self.earlier.get(self.plugin)
        is_an_old_one = record_type not in self.saved_types
        if own is None or not self.saved_types or not is_an_old_one:
            return None
        return SentText(None, replaces={self.plugin: own})

    def sent(self) -> SentText:
        """The text in place of all the earlier copies."""
        return SentText(self.text, replaces=dict(self.earlier))

    def note_saved(self, record_type: str, kept_text: str | None) -> None:
        """Take in that a record is saved, and which text the store keeps with it."""
        self.saved_types.add(record_type)
        if self.text is not None:
            self.has_no_place = kept_text != self.text
        elif kept_text is not None:
            self.earlier[self.plugin] = kept_text


class RecordsOfIngest(RecordStoreWrapper):
    """The records of a tenant, for one plugin in one ingest.

    What the plugin stores or deletes under the URIs that it was given takes along what
    becomes of the texts there.
    """

    def __init__(
        self, store: RecordStore, plugin: str, items: Mapping[str, _Item]
    ) -> None:
        super().__init__(store)
        self._plugin = plugin
        self._items = items

    @classmethod
    async def start(
        cls,
        store: RecordStore,
        plugin: str,
        uris: Iterable[str],
        texts: Mapping[str, str],
    ) -> "RecordsOfIngest":
        """Look at what there is before the plugin starts.

        Args:
            store: Where the records are.
            plugin: The plugin's name.
            uris: All URIs that it is given.
            texts: The texts that were sent in, by URI. The plugin reads the others
                from their source.
        """
        items = {
            uri: _Item(plugin, texts.get(uri), await store.sent_texts_at(uri))
            for uri in uris
        }
        return cls(store, plugin, items)

    def _item_of(self, key: RecordKey) -> _Item | None:
        return self._items.get(key.uri) if key.plugin == self._plugin else None

    async def save(self, record: RecordDraft) -> SavedRecord:
        item = self._item_of(record.key)
        if item is None:
            return await super().save(record)
        record_type = record.key.record_type
        if record.parent_id is None:
            sent = item.sent_with_a_record()
        else:
            sent = item.sent_with_the_end_of(record_type)
        saved = await super().save(replace(record, sent=sent))
        if not saved.is_segment:
            item.note_saved(record_type, saved.sent_text)
        return saved

    async def replace_source(
        self, source: SourceDraft, *, replacing: Revision
    ) -> SavedSource:
        key = source.document.key
        item = self._item_of(key)
        if item is None:
            return await super().replace_source(source, replacing=replacing)
        source = replace(source, sent=item.sent_with_a_record())
        saved = await super().replace_source(source, replacing=replacing)
        item.note_saved(key.record_type, saved.sent_text)
        return saved

    async def delete(self, key: RecordKey, sent: SentText | None = None) -> int:
        if item := self._item_of(key):
            sent = item.sent_with_the_end_of(key.record_type)
        return await super().delete(key, sent)

    async def finish(self, reported: set[str], failures: Mapping[str, str]) -> None:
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
        for uri, item in self._items.items():
            was_sent_in = item.text is not None
            is_settled = bool(item.saved_types) if was_sent_in else uri not in reported
            if uri not in failures and not is_settled:
                await self.keep_sent_text(uri, self._plugin, item.sent())
