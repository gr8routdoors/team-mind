"""
SPEC-004 / STORY-005: Composite Scoring in Retrieval
SPEC-004 / STORY-006: Tombstone Support
"""

import pytest
from stored import (
    ANY_VECTOR,
    WHOLE_RECORD,
    count_parts,
    find_uris,
    hide,
    make_older,
    rate,
    save_record,
    show,
    vector,
)
from tool_calls import ask

from team_mind_mcp.feedback import FeedbackPlugin
from team_mind_mcp.storage import Feedback, StorageAdapter
from team_mind_mcp.storage.interface import MOST_NEIGHBORS
from team_mind_mcp.storage.scoring import SCORE_INFLUENCE, rank_by_meaning
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
async def equally_near(storage: StorageAdapter) -> None:
    """Records that only differ in their feedback, and one of another plugin."""
    await save_record(storage, "unrated")
    await rate(storage, await save_record(storage, "liked"), 5)
    await rate(storage, await save_record(storage, "disliked"), -3)
    await hide(storage, await save_record(storage, "hidden"))
    elsewhere = await save_record(
        storage, "elsewhere", plugin="other", record_type="task"
    )
    await rate(storage, elsewhere, 4)


# --- STORY-005: Composite Scoring in Retrieval ---


@pytest.mark.usefixtures("equally_near")
async def test_better_rated_records_come_first(storage: StorageAdapter) -> None:
    """
    STORY-005 / AC-001: Weighted Results Differ from Unweighted
    STORY-006 / AC-001: Tombstoned Excluded from Search
    """
    # Given records at the same distance, with different feedback
    # When they are searched, then their feedback decides, and the hidden one is out
    assert await find_uris(storage) == ["liked", "elsewhere", "unrated", "disliked"]


async def test_without_feedback_the_nearest_record_comes_first(
    storage: StorageAdapter,
) -> None:
    """
    STORY-005 / AC-002: No Weights Equals Baseline
    """
    # Given records without feedback, saved farthest first
    await save_record(storage, "far", near=vector(0.0, 1.0))
    await save_record(storage, "near", near=vector(1.0))

    # When they are searched, then only the distance decides
    assert await find_uris(storage, near=vector(1.0)) == ["near", "far"]


async def test_a_faded_score_ranks_by_what_is_left_of_it(
    storage: StorageAdapter,
) -> None:
    """
    STORY-005 / AC-003: Decay Reduces Effective Score Over Time
    """
    # Given a score of 5 that is one half-life old, so that 2.5 of it is left
    faded = await save_record(storage, "faded", half_life_days=30)
    await rate(storage, faded, 5)
    make_older(storage, faded, days=30)

    # And scores just above and just below that, which don't fade
    await save_record(storage, "above", starting_score=2.6)
    await save_record(storage, "below", starting_score=2.4)

    # When they are searched, then it comes between the two
    assert await find_uris(storage) == ["above", "faded", "below"]


@pytest.mark.parametrize(
    ("half_life_days", "days_old", "counted"),
    [
        pytest.param(30, 0, 4, id="AC-003 new"),
        pytest.param(30, 30, 2, id="AC-003 after one half-life"),
        pytest.param(30, 60, 1, id="AC-003 after two half-lives"),
        pytest.param(None, 365, 4, id="AC-004 without decay"),
    ],
)
async def test_a_half_life_halves_what_counts_of_a_score(
    storage: StorageAdapter,
    half_life_days: float | None,
    days_old: int,
    counted: float,
) -> None:
    """
    STORY-005 / AC-003: Decay Reduces Effective Score Over Time
    STORY-005 / AC-004: No Decay Means Full Score
    """
    # Given a record with a score of 4
    record = await save_record(storage, half_life_days=half_life_days)
    await rate(storage, record, 4)

    # When time passes
    make_older(storage, record, days=days_old)
    [found] = await storage.find_nearest(ANY_VECTOR, limit=1)

    # Then the score still reads 4, and the ranking counts what is left of it
    weighed = (found.distance - rank_by_meaning(found)) / SCORE_INFLUENCE
    assert found.score == 4
    assert weighed == pytest.approx(counted, abs=0.001)


@pytest.mark.usefixtures("equally_near")
async def test_filters_keep_the_order_by_feedback(storage: StorageAdapter) -> None:
    """
    STORY-005 / AC-005: Plugin and Record Type Filters Still Work
    """
    # Given rated records of two plugins
    # When only one plugin and record type is searched
    found = await find_uris(storage, plugins=["notes"], record_types=["note"])

    # Then the other's record is left out, and the rest are in order
    assert found == ["liked", "unrated", "disliked"]


async def test_a_well_rated_record_passes_nearer_ones(storage: StorageAdapter) -> None:
    # Given two records near the search, and a well rated one slightly further away
    await save_record(storage, "nearest", near=vector(0.0))
    await save_record(storage, "near", near=vector(0.1))
    well_rated = await save_record(storage, "well rated", near=vector(0.2))
    await rate(storage, well_rated, 5)

    # When one result is asked for, then the well rated one is returned
    assert await find_uris(storage, near=vector(0.0), limit=1) == ["well rated"]


async def test_records_that_are_filtered_out_take_no_places(
    storage: StorageAdapter,
) -> None:
    # Given one record of a type, behind many nearer ones of another
    for n in range(30):
        await save_record(storage, f"near {n}", near=vector(0.0))
    await save_record(storage, "far", near=vector(0.5), record_type="recipe")

    # When one record of that type is asked for, then it is found
    found = await find_uris(storage, near=vector(0.0), limit=1, record_types=["recipe"])
    assert found == ["far"]


async def test_a_large_limit_is_served_up_to_what_one_search_can_find(
    storage: StorageAdapter,
) -> None:
    # Given a record
    await save_record(storage, "note://1")

    # When as many are asked for as one search can find, then it is returned
    most = MOST_NEIGHBORS
    assert await find_uris(storage, limit=most) == ["note://1"]

    # And when more are asked for, then the caller is told the most there can be
    with pytest.raises(ValueError, match="at most 4096 records"):
        await find_uris(storage, limit=most + 1)


# --- STORY-006: Tombstone Support ---


async def test_a_record_can_be_hidden_and_shown_again(
    tenants: TenantStorageManager, storage: StorageAdapter
) -> None:
    """
    STORY-006 / AC-002: Tombstone via Feedback Tool
    STORY-006 / AC-003: Un-Tombstone Restores Document
    STORY-006 / AC-004: Tombstoned Row Still in Database
    """
    # Given a record
    feedback = FeedbackPlugin(tenants)
    record = await save_record(storage, "note://1")

    # When it is hidden with the feedback tool
    hidden = await ask(
        feedback, "provide_feedback", doc_id=record, signal=0, tombstone=True
    )

    # Then no search finds it, though all of it is still stored
    assert hidden["tombstoned"] is True
    assert await find_uris(storage) == []
    assert count_parts(storage, record) == WHOLE_RECORD

    # When it is shown again, then it is found again
    shown = await ask(
        feedback, "provide_feedback", doc_id=record, signal=0, tombstone=False
    )
    assert shown["tombstoned"] is False
    assert await find_uris(storage) == ["note://1"]


async def test_hiding_a_record_is_no_rating(storage: StorageAdapter) -> None:
    """
    ADR-003: A signal of 0 given with a tombstone leaves the score alone
    """
    # Given a record that was rated twice
    record = await save_record(storage)
    await rate(storage, record, 5)
    await rate(storage, record, 4)

    # When it is hidden and shown again
    hidden = await hide(storage, record)
    shown = await show(storage, record)

    # Then its score and its number of ratings are the same
    for result in (hidden, shown):
        assert (result.score, result.ratings) == (4.5, 2)

    # And a rating counts, also when it hides the record
    rated = await storage.add_feedback(record, Feedback(signal=-3, hidden=True))
    assert (rated.score, rated.ratings) == (2.0, 3)
    neutral = await rate(storage, record, 0)
    assert (neutral.score, neutral.ratings) == (1.5, 4)
