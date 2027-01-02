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
    make_older,
    save_record,
    vector,
)
from tool_calls import ask

from team_mind_mcp.feedback import FeedbackPlugin
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.storage.interface import MOST_NEIGHBORS
from team_mind_mcp.storage.scoring import SCORE_INFLUENCE, rank_by_meaning
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
def equally_near(storage: StorageAdapter) -> None:
    """Records that only differ in their feedback, and one of another plugin."""
    save_record(storage, "unrated")
    storage.update_weight(save_record(storage, "liked"), signal=5)
    storage.update_weight(save_record(storage, "disliked"), signal=-3)
    storage.update_weight(save_record(storage, "hidden"), signal=0, tombstone=True)
    elsewhere = save_record(storage, "elsewhere", plugin="other", record_type="task")
    storage.update_weight(elsewhere, signal=4)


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
    save_record(storage, "far", near=vector(0.0, 1.0))
    save_record(storage, "near", near=vector(1.0))

    # When they are searched, then only the distance decides
    assert await find_uris(storage, near=vector(1.0)) == ["near", "far"]


async def test_a_faded_score_ranks_by_what_is_left_of_it(
    storage: StorageAdapter,
) -> None:
    """
    STORY-005 / AC-003: Decay Reduces Effective Score Over Time
    """
    # Given a score of 5 that is one half-life old, so that 2.5 of it is left
    faded = save_record(storage, "faded", half_life_days=30)
    storage.update_weight(faded, signal=5)
    make_older(storage, faded, days=30)

    # And scores just above and just below that, which don't fade
    save_record(storage, "above", starting_score=2.6)
    save_record(storage, "below", starting_score=2.4)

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
    record = save_record(storage, half_life_days=half_life_days)
    storage.update_weight(record, signal=4)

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
    save_record(storage, "nearest", near=vector(0.0))
    save_record(storage, "near", near=vector(0.1))
    well_rated = save_record(storage, "well rated", near=vector(0.2))
    storage.update_weight(well_rated, signal=5)

    # When one result is asked for, then the well rated one is returned
    assert await find_uris(storage, near=vector(0.0), limit=1) == ["well rated"]


async def test_records_that_are_filtered_out_take_no_places(
    storage: StorageAdapter,
) -> None:
    # Given one record of a type, behind many nearer ones of another
    for _ in range(30):
        save_record(storage, "near", near=vector(0.0))
    save_record(storage, "far", near=vector(0.5), record_type="recipe")

    # When one record of that type is asked for, then it is found
    found = await find_uris(storage, near=vector(0.0), limit=1, record_types=["recipe"])
    assert found == ["far"]


async def test_a_large_limit_is_served_up_to_what_one_search_can_find(
    storage: StorageAdapter,
) -> None:
    # Given a record
    save_record(storage, "note://1")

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
    record = save_record(storage, "note://1")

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


def test_hiding_a_record_is_no_rating(storage: StorageAdapter) -> None:
    """
    ADR-003: A signal of 0 given with a tombstone leaves the score alone
    """
    # Given a record that was rated twice
    record = save_record(storage)
    storage.update_weight(record, signal=5)
    storage.update_weight(record, signal=4)

    # When it is hidden and shown again
    hidden = storage.update_weight(record, signal=0, tombstone=True)
    shown = storage.update_weight(record, signal=0, tombstone=False)

    # Then its score and its number of ratings are the same
    for result in (hidden, shown):
        assert (result["usage_score"], result["signal_count"]) == (4.5, 2)

    # And a rating counts, also when it is given together with a tombstone
    rated = storage.update_weight(record, signal=-3, tombstone=False)
    assert (rated["usage_score"], rated["signal_count"]) == (2.0, 3)
    neutral = storage.update_weight(record, signal=0)
    assert (neutral["usage_score"], neutral["signal_count"]) == (1.5, 4)
