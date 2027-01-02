"""
What a store finds, by closeness to a vector and by score.

SPEC-001 / STORY-002: Embedded Storage Engine
SPEC-007 / STORY-003: Starting Score
SPEC-010 / STORY-004: Metadata Search Filters
SPEC-010 / STORY-005: Weight-Ranked Retrieval
SPEC-011 / STORY-004: Parent ID in Search Results
SPEC-012 / STORY-002: Save a Record without a Vector
"""

from collections.abc import Awaitable, Callable, Sequence
from typing import TypeAlias

import pytest
from stored import (
    ANY_VECTOR,
    at_distance,
    find_nearest,
    find_uris,
    hide,
    rate,
    save_parent,
    save_record,
    show,
    vector,
)
from stores import StoreUnderTest

from team_mind_mcp.search import find_by_meaning
from team_mind_mcp.storage import (
    NO_FILTERS,
    FoundRecord,
    MetadataFilters,
    NearRecord,
    RatedRecord,
    RecordStore,
    SearchFilters,
)

Search: TypeAlias = Callable[..., Awaitable[Sequence[FoundRecord]]]


async def by_meaning(
    records: RecordStore, filters: SearchFilters = NO_FILTERS, *, limit: int = 5
) -> list[NearRecord]:
    await records.wait_until_findable()
    return await find_by_meaning(records, ANY_VECTOR, limit=limit, filters=filters)


async def by_score(
    records: RecordStore, filters: SearchFilters = NO_FILTERS, *, limit: int = 5
) -> list[RatedRecord]:
    await records.wait_until_findable()
    return await records.find_best_rated(limit=limit, filters=filters)


both_ways = pytest.mark.parametrize("search", [by_meaning, by_score])


def uris(found: Sequence[FoundRecord]) -> list[str]:
    return [record.uri for record in found]


# --- What is found, and in which order ---


async def test_the_nearest_records_are_found_in_order(records: RecordStore) -> None:
    """SPEC-001 / STORY-002 / AC-004: Retrieve by Vector Similarity"""
    # Given three records, with the nearest neither first nor last
    await save_record(records, "farthest", near=vector(-1.0))
    await save_record(records, "nearest", near=vector(1.0))
    await save_record(records, "near", near=vector(0.0, 1.0))

    # When two are asked for, then they are the nearest two, best first
    assert await find_uris(records, near=vector(1.0), limit=2) == ["nearest", "near"]


@both_ways
async def test_a_higher_starting_score_comes_first(
    records: RecordStore, search: Search
) -> None:
    """
    SPEC-007 / STORY-003 / AC-004: Higher Initial Score Ranks Higher
    SPEC-010 / STORY-005: Results are ranked by their score, up to the limit
    """
    # Given equally near records, with the best neither first nor last
    await save_record(records, "low", starting_score=0.1)
    await save_record(records, "high", starting_score=0.9)
    await save_record(records, "middle", starting_score=0.5)

    # When two are asked for, then they are the best two, best first
    assert uris(await search(records, limit=2)) == ["high", "middle"]


async def test_a_ranking_by_score_counts_what_is_left_of_it(
    store: StoreUnderTest, records: RecordStore
) -> None:
    """SPEC-010 / STORY-005: The score is counted with its decay"""
    # Given a score of 4 of which half is left, between two that don't fade
    faded = await save_record(records, "faded", starting_score=4.0, half_life_days=30)
    store.make_older(records, faded, days=30)
    await save_record(records, "above", starting_score=2.1)
    await save_record(records, "below", starting_score=1.9)

    # When all are ranked by their score
    found = await by_score(records)

    # Then it comes between the two, and still says what its score was
    assert uris(found) == ["above", "faded", "below"]
    assert found[1].score == 4.0
    assert found[1].score_left == pytest.approx(2.0, abs=0.001)


async def test_the_score_does_not_change_what_is_nearest(
    store: StoreUnderTest, records: RecordStore
) -> None:
    """SPEC-013 / STORY-002: The store finds, and Team Mind ranks"""
    # Given a record that is rated well, and a nearer one that is hidden
    await save_record(records, "near", near=at_distance(0.1))
    liked = await save_record(
        records, "liked", near=at_distance(0.2), half_life_days=30
    )
    await rate(records, liked, 5)
    store.make_older(records, liked, days=60)
    hidden = await save_record(records, "hidden", near=ANY_VECTOR)
    await hide(records, hidden)

    # When the store is asked for the nearest
    near, far = await find_nearest(records)

    # Then they come by their distance, with what their rank depends on
    assert (near.uri, far.uri) == ("near", "liked")
    assert near.distance == pytest.approx(0.1)
    assert far.distance == pytest.approx(0.2)
    assert (far.score, far.half_life_days) == (5, 30)
    assert far.age_in_days == pytest.approx(60, abs=0.01)


@both_ways
async def test_a_result_has_the_whole_record_and_its_parent(
    records: RecordStore, search: Search
) -> None:
    """
    SPEC-011 / STORY-004 / AC-001: A search by closeness gives each parent's id
    SPEC-011 / STORY-004 / AC-002: So does a ranking by score
    SPEC-011 / STORY-004 / AC-003: The other fields are as they were
    SPEC-011 / STORY-004 / AC-004: A parent itself is never found
    """
    # Given a document with a segment, and a record on its own
    parent = await save_parent(records, "file:///page.md")
    segment = await save_record(
        records,
        "file:///page.md#1",
        {"title": "Part"},
        parent_id=parent,
        starting_score=2.0,
    )
    alone = await save_record(records, "note://1", plugin="other", record_type="task")

    # When everything is searched
    first, second = await search(records)

    # Then the segment is found with its parent's id
    assert (first.id, first.uri) == (segment, "file:///page.md#1")
    assert (first.plugin, first.record_type) == ("notes", "note")
    assert first.metadata == {"title": "Part"}
    assert first.score == 2.0
    assert first.parent_id == parent

    # And the other record has none
    assert (second.id, second.parent_id) == (alone, None)


async def test_a_record_without_a_vector_is_found_by_its_metadata(
    records: RecordStore,
) -> None:
    """SPEC-012 / STORY-002 / AC-003: Found by Its Metadata, Not by Closeness"""
    # Given two records without a vector
    for name in ("Acme", "Globex"):
        await save_record(records, f"company://{name}", {"name": name}, near=None)

    # When one is searched by its metadata, then only a search by score finds it
    wanted = {"name": "Acme"}
    assert uris(await by_score(records, SearchFilters(metadata=wanted))) == [
        "company://Acme"
    ]
    assert await by_meaning(records, SearchFilters(metadata=wanted)) == []


# --- Filters ---


@pytest.fixture
async def notes(records: RecordStore) -> int:
    """Four notes, and a hidden one that is like the first. Returns its id."""
    await save_record(records, "rain", {"topic": "weather", "mood": "sad"})
    await save_record(records, "sun", {"topic": "weather", "mood": "happy"})
    await save_record(records, "election", {"topic": "news"})
    await save_record(records, "empty")
    hidden = await save_record(records, "fog", {"topic": "weather", "mood": "sad"})
    await hide(records, hidden)
    return hidden


@pytest.mark.usefixtures("notes")
@pytest.mark.parametrize(
    ("filters", "found"),
    [
        pytest.param(None, ["election", "empty", "rain", "sun"], id="no filters"),
        pytest.param({}, ["election", "empty", "rain", "sun"], id="empty filters"),
        pytest.param({"topic": "weather"}, ["rain", "sun"], id="one field"),
        pytest.param({"topic": "weather", "mood": "sad"}, ["rain"], id="two fields"),
        pytest.param({"topic": "news", "mood": "sad"}, [], id="not both"),
        pytest.param({"topic": "sports"}, [], id="another value"),
        pytest.param({"record_type_v2": "sad"}, [], id="a field nobody has"),
    ],
)
@both_ways
async def test_a_result_has_every_field_that_is_asked_for(
    records: RecordStore,
    search: Search,
    filters: dict[str, str] | None,
    found: list[str],
) -> None:
    """SPEC-010 / STORY-004: Metadata filters"""
    # Given notes with different metadata, one of them without any
    # When they are filtered, then a note needs all the fields with these values
    results = await search(records, SearchFilters(metadata=filters))
    assert sorted(uris(results)) == found


@both_ways
async def test_a_hidden_record_is_not_found_by_its_metadata(
    records: RecordStore, search: Search, notes: int
) -> None:
    """SPEC-010 / STORY-004: A hidden record stays hidden"""
    # Given a note, and a hidden one with the same metadata
    sad = {"mood": "sad"}
    assert uris(await search(records, SearchFilters(metadata=sad))) == ["rain"]

    # When the hidden one is shown again, then both are found
    await show(records, notes)
    assert sorted(uris(await search(records, SearchFilters(metadata=sad)))) == [
        "fog",
        "rain",
    ]


@pytest.mark.parametrize(
    ("filters", "found"),
    [
        (SearchFilters(plugins=["notes"]), ["note", "task"]),
        (SearchFilters(record_types=["note"]), ["note", "other note"]),
        (SearchFilters(plugins=["notes"], record_types=["note"]), ["note"]),
        (SearchFilters(plugins=["notes", "other"]), ["note", "other note", "task"]),
        (SearchFilters(plugins=[]), []),
        (SearchFilters(record_types=[]), []),
    ],
)
@both_ways
async def test_a_search_can_be_kept_to_plugins_and_record_types(
    records: RecordStore, search: Search, filters: SearchFilters, found: list[str]
) -> None:
    """SPEC-010 / STORY-005: The other filters still apply"""
    # Given records of two plugins and two types
    await save_record(records, "note")
    await save_record(records, "task", record_type="task")
    await save_record(records, "other note", plugin="other")

    # When only some are asked for, then only those are found
    assert sorted(uris(await search(records, filters))) == found


@pytest.mark.parametrize(
    ("wanted", "found"),
    [
        ({"size": 3}, ["number"]),
        ({"size": 3.0}, ["number"]),
        ({"size": "3"}, ["text"]),
        ({"size": 1}, []),
        ({"size": True}, ["truth"]),
        ({"size": "true"}, []),
    ],
)
@both_ways
async def test_a_field_has_to_have_the_type_that_is_asked_for(
    records: RecordStore, search: Search, wanted: MetadataFilters, found: list[str]
) -> None:
    """SPEC-013 / STORY-002: A filter compares a value with its type"""
    # Given records whose field looks alike
    await save_record(records, "number", {"size": 3})
    await save_record(records, "text", {"size": "3"})
    await save_record(records, "truth", {"size": True})
    await save_record(records, "nothing", {"size": None})

    # When one value is asked for, then only the record with exactly that is found
    assert uris(await search(records, SearchFilters(metadata=wanted))) == found


@pytest.mark.parametrize(
    "field", ["bad-key!", "'; DROP TABLE documents; --", "", "status\n"]
)
@both_ways
async def test_a_filter_takes_only_plain_field_names(
    records: RecordStore, search: Search, field: str
) -> None:
    """SPEC-010 / STORY-004: A field name can't be part of a query"""
    with pytest.raises(ValueError, match="Invalid metadata filter key"):
        await search(records, SearchFilters(metadata={field: "value"}))
