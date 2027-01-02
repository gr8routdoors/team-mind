"""
Tests for score averaging and for saving a record again.
"""

from dataclasses import replace

import pytest
from stored import (
    find_uris,
    rate,
    read_record,
    read_records,
    read_vector,
    read_weight,
    save_copy,
    save_record,
    vector,
)

from team_mind_mcp.storage import StorageAdapter

# --- Score averaging (cumulative moving average) ---


@pytest.mark.parametrize(
    ("signals", "average"),
    [
        pytest.param([5] * 20, 5.0, id="only the best"),
        pytest.param([-5] * 20, -5.0, id="only the worst"),
        pytest.param([5] * 100 + [-5], 495 / 101, id="one outlier barely counts"),
        pytest.param([5, 5, 5, -3, -3], 1.8, id="mixed"),
    ],
)
async def test_a_score_is_the_average_of_its_signals(
    storage: StorageAdapter, signals: list[int], average: float
) -> None:
    # Given a record without a starting score
    record = await save_record(storage)

    # When it is rated
    for signal in signals:
        await rate(storage, record, signal)

    # Then its score is the average, and each rating is counted
    weight = read_weight(storage, record)
    assert weight.usage_score == pytest.approx(average)
    assert weight.signal_count == len(signals)


@pytest.mark.parametrize(
    ("starting_score", "signals", "expected"),
    [
        (0.8, [3], 3.8),  # Added to the first signal
        (0.8, [3, 3, 3, 3], 3.2),  # and fading as more arrive
        (0.8, [-5, 5], 0.4),
        (0.8, [5], 5.0),  # Never past the highest signal
        (0.0, [3], 3.0),
    ],
)
async def test_a_starting_score_counts_alongside_the_signals(
    storage: StorageAdapter, starting_score: float, signals: list[int], expected: float
) -> None:
    # Given a record with a starting score
    record = await save_record(storage, starting_score=starting_score)

    # When it is rated
    for signal in signals:
        await rate(storage, record, signal)

    # Then the score holds both
    weight = read_weight(storage, record)
    assert weight.usage_score == pytest.approx(expected)
    assert weight.signal_count == len(signals)


@pytest.mark.parametrize("signals", [[-5], [0], [1], [5], [5, 1], [-5, 5, 3]])
async def test_equal_feedback_never_puts_a_reliable_record_behind(
    storage: StorageAdapter, signals: list[int]
) -> None:
    # Given a record with a starting score and one without
    reliable = await save_record(storage, "reliable", starting_score=0.8)
    unknown = await save_record(storage, "unknown")

    # When both get the same feedback
    # Then the reliable one is never the lower of the two
    for signal in signals:
        higher = await rate(storage, reliable, signal)
        lower = await rate(storage, unknown, signal)
        assert higher.score >= lower.score


# --- Saving a record again ---


async def test_an_update_changes_the_metadata_and_nothing_else(
    storage: StorageAdapter,
) -> None:
    # Given a rated record
    record = await save_record(
        storage, "file:///original.md", {"version": 1}, starting_score=0.5
    )
    await rate(storage, record, 5)
    before = read_record(storage, record)
    weight = read_weight(storage, record)

    # When it is saved again with other metadata, and without a starting score
    changed = {"version": 2, "new_field": True}
    again = await save_record(storage, "file:///original.md", changed, near=vector(1.0))

    # Then it has the new metadata, and the same id, address, type and weight
    assert again == record
    assert read_records(storage) == [replace(before, metadata=changed)]
    assert read_weight(storage, record) == weight


async def test_an_updated_record_is_found_by_its_new_vector(
    storage: StorageAdapter,
) -> None:
    # Given two records, of which only the second is near the search
    moving = await save_record(storage, "moving", near=vector(1.0))
    await save_record(storage, "staying", near=vector(0.0, 0.9))
    search = vector(0.0, 1.0)
    assert await find_uris(storage, near=search) == ["staying", "moving"]

    # When the first is saved again with exactly the vector that is searched for
    await save_record(storage, "moving", near=search)

    # Then it is found first
    assert read_vector(storage, moving) == search
    assert await find_uris(storage, near=search) == ["moving", "staying"]


async def test_the_oldest_of_several_records_is_updated(
    storage: StorageAdapter,
) -> None:
    # Given an older file with two records under one key
    oldest = await save_record(storage, metadata={"version": 1})
    copy = save_copy(storage, oldest)

    # When a record is saved under that key
    saved = await save_record(storage, metadata={"version": 2})

    # Then it takes the place of the first
    assert saved == oldest
    versions = {each.id: each.metadata["version"] for each in read_records(storage)}
    assert versions == {oldest: 2, copy: 1}
