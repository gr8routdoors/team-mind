"""A store in front of another one, for what has to happen around some of its calls."""

from collections import Counter
from collections.abc import AsyncIterator

from team_mind_mcp.storage.interface import RecordStore
from team_mind_mcp.storage.records import (
    NO_FILTERS,
    Document,
    Feedback,
    FeedbackEntry,
    NearRecord,
    RatedRecord,
    RecordDraft,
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


class RecordStoreWrapper(RecordStore):
    """Hands every call on to another store. A subclass changes some of them."""

    def __init__(self, store: RecordStore) -> None:
        self._store = store

    async def save(self, record: RecordDraft) -> SavedRecord:
        return await self._store.save(record)

    async def find_source(self, key: RecordKey) -> StoredSource:
        return await self._store.find_source(key)

    async def replace_source(
        self, source: SourceDraft, *, replacing: Revision
    ) -> SavedSource:
        return await self._store.replace_source(source, replacing=replacing)

    async def delete(self, key: RecordKey, sent: SentText | None = None) -> int:
        return await self._store.delete(key, sent)

    async def versions_at(self, uri: str, plugin: str) -> list[StoredVersion]:
        return await self._store.versions_at(uri, plugin)

    async def documents_at(self, uri: str) -> list[Document]:
        return await self._store.documents_at(uri)

    async def sent_texts_at(self, uri: str) -> dict[str, str]:
        return await self._store.sent_texts_at(uri)

    async def keep_sent_text(self, uri: str, plugin: str, sent: SentText) -> None:
        await self._store.keep_sent_text(uri, plugin, sent)

    async def find_nearest(
        self, vector: Vector, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[NearRecord]:
        return await self._store.find_nearest(vector, limit=limit, filters=filters)

    async def find_best_rated(
        self, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[RatedRecord]:
        return await self._store.find_best_rated(limit=limit, filters=filters)

    async def add_feedback(self, record_id: int, feedback: Feedback) -> RecordScore:
        return await self._store.add_feedback(record_id, feedback)

    async def feedback_at(self, uris: list[str], *, limit: int) -> list[FeedbackEntry]:
        return await self._store.feedback_at(uris, limit=limit)

    async def has_outdated_vectors(self) -> bool:
        return await self._store.has_outdated_vectors()

    async def count_vectors(self) -> Counter[RecordType]:
        return await self._store.count_vectors()

    def each_record(self, record_type: RecordType) -> AsyncIterator[StoredRecord]:
        return self._store.each_record(record_type)

    async def replace_vector(self, record: StoredRecord, vector: Vector) -> None:
        await self._store.replace_vector(record, vector)

    async def mark_vectors_current(self) -> None:
        await self._store.mark_vectors_current()

    async def wait_until_findable(self) -> None:
        await self._store.wait_until_findable()
