"""Saves, rates and finds records for a test, in whichever store it is given."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from math import hypot, sqrt
from typing import Any

from team_mind_mcp.search import find_by_meaning
from team_mind_mcp.storage import (
    DocumentDraft,
    Feedback,
    MetadataFilters,
    NearRecord,
    RatedRecord,
    RecordDraft,
    RecordKey,
    RecordScore,
    RecordStore,
    SearchFilters,
    SentText,
    SourceDraft,
)

VECTOR_SIZE = 768


def vector(*direction: float) -> list[float]:
    """A vector with a length of 1, as all are, that points this way."""
    length = hypot(*direction)
    numbers = [number / length for number in direction]
    return [*numbers, *[0.0] * (VECTOR_SIZE - len(numbers))]


# For records and searches where closeness doesn't matter.
ANY_VECTOR = vector(1.0)


def at_distance(distance: float) -> list[float]:
    """A vector that is this far from ``ANY_VECTOR``, from 0 to 2."""
    along = 1 - distance**2 / 2
    return vector(along, sqrt(1 - along**2))


# --- Saving ---


async def save_record(
    records: RecordStore,
    uri: str = "note://1",
    metadata: Mapping[str, Any] | None = None,
    *,
    near: list[float] | None = ANY_VECTOR,
    plugin: str = "notes",
    record_type: str = "note",
    parent_id: int | None = None,
    starting_score: float = 0.0,
    half_life_days: float | None = None,
    content_hash: str = "",
    plugin_version: str = "0.0.0",
) -> int:
    """Save a record that a search finds near a vector, and return its id.

    It takes the place of the one with the same URI, plugin and type, if there is one.
    """
    record = RecordDraft(
        key=RecordKey(uri, plugin, record_type),
        metadata=dict(metadata or {}),
        content_hash=content_hash,
        plugin_version=plugin_version,
        vector=near,
        starting_score=starting_score,
        half_life_days=half_life_days,
        parent_id=parent_id,
    )
    saved = await records.save(record)
    return saved.id


async def save_parent(
    records: RecordStore,
    uri: str = "note://1",
    metadata: Mapping[str, Any] | None = None,
    *,
    plugin: str = "notes",
    record_type: str = "document",
    content_hash: str = "",
    plugin_version: str = "0.0.0",
) -> int:
    """Save a document that only holds its segments, and return its id.

    A segment is a record saved with this id as its ``parent_id``.
    """
    document = DocumentDraft(
        key=RecordKey(uri, plugin, record_type),
        metadata=dict(metadata or {}),
        content_hash=content_hash,
        plugin_version=plugin_version,
    )
    stored = await records.find_source(document.key)
    saved = await records.replace_source(
        SourceDraft(document, segments=[]), replacing=stored.revision
    )
    return saved.document_id


async def keep_text(
    records: RecordStore, uri: str, plugin: str, text: str | None
) -> None:
    """Keep a text with what a plugin stored, as the only one that was ever sent in."""
    earlier = await records.sent_texts_at(uri)
    await records.keep_sent_text(uri, plugin, SentText(text, replaces=earlier))


# --- Rating ---


async def rate(
    records: RecordStore, record_id: int, signal: int, reason: str | None = None
) -> RecordScore:
    """Rate a record, and return what its score is by now."""
    feedback = Feedback(signal=signal, reason=reason)
    return await records.add_feedback(record_id, feedback)


async def hide(records: RecordStore, record_id: int) -> RecordScore:
    """Hide a record from every search, and return what its score is by now."""
    return await records.add_feedback(record_id, Feedback(signal=0, hidden=True))


async def show(records: RecordStore, record_id: int) -> RecordScore:
    """Show a hidden record again, and return what its score is by now."""
    return await records.add_feedback(record_id, Feedback(signal=0, hidden=False))


def is_just_now(moment: str) -> bool:
    """Whether a stored time is that of this test, give or take a few minutes."""
    then = datetime.fromisoformat(moment).replace(tzinfo=UTC)
    return abs(datetime.now(UTC) - then) < timedelta(minutes=5)


# --- Searching ---
#
# Each of these waits first until what the test has saved can be found.


async def find_uris(
    records: RecordStore,
    near: list[float] = ANY_VECTOR,
    *,
    limit: int = 10,
    plugins: list[str] | None = None,
    record_types: list[str] | None = None,
    metadata: MetadataFilters | None = None,
) -> list[str]:
    """The URIs of the records that a search by meaning finds, best first."""
    filters = SearchFilters(
        plugins=plugins, record_types=record_types, metadata=metadata
    )
    await records.wait_until_findable()
    found = await find_by_meaning(records, near, limit=limit, filters=filters)
    return [record.uri for record in found]


async def find_nearest(
    records: RecordStore, near: list[float] = ANY_VECTOR, *, limit: int = 10
) -> list[NearRecord]:
    """The records that are nearest to a vector, before they are ranked."""
    await records.wait_until_findable()
    return await records.find_nearest(near, limit=limit)


async def find_all(records: RecordStore) -> list[RatedRecord]:
    """Every record that a search by score finds, by its URI."""
    await records.wait_until_findable()
    found = await records.find_best_rated(limit=100)
    return sorted(found, key=lambda record: record.uri)
