"""
Tests for score averaging, document updates, and document deletion.
"""

from dataclasses import replace

import pytest
from stored import (
    NOTHING,
    count_parts,
    find_uris,
    read_record,
    read_records,
    read_vector,
    read_weight,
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
def test_a_score_is_the_average_of_its_signals(
    storage: StorageAdapter, signals: list[int], average: float
) -> None:
    # Given a record without a starting score
    record = save_record(storage)

    # When it is rated
    for signal in signals:
        storage.update_weight(record, signal=signal)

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
def test_a_starting_score_counts_alongside_the_signals(
    storage: StorageAdapter, starting_score: float, signals: list[int], expected: float
) -> None:
    # Given a record with a starting score
    record = save_record(storage, starting_score=starting_score)

    # When it is rated
    for signal in signals:
        storage.update_weight(record, signal=signal)

    # Then the score holds both
    weight = read_weight(storage, record)
    assert weight.usage_score == pytest.approx(expected)
    assert weight.signal_count == len(signals)


@pytest.mark.parametrize("signals", [[-5], [0], [1], [5], [5, 1], [-5, 5, 3]])
def test_equal_feedback_never_puts_a_reliable_record_behind(
    storage: StorageAdapter, signals: list[int]
) -> None:
    # Given a record with a starting score and one without
    reliable = save_record(storage, "reliable", starting_score=0.8)
    unknown = save_record(storage, "unknown")

    # When both get the same feedback
    # Then the reliable one is never the lower of the two
    for signal in signals:
        higher = storage.update_weight(reliable, signal=signal)["usage_score"]
        lower = storage.update_weight(unknown, signal=signal)["usage_score"]
        assert higher >= lower


# --- update_payload ---


def test_an_update_changes_the_metadata_and_nothing_else(
    storage: StorageAdapter,
) -> None:
    # Given a rated record
    record = save_record(storage, "file:///original.md", {"version": 1})
    storage.update_weight(record, signal=5)
    before = read_record(storage, record)
    weight = read_weight(storage, record)

    # When it is updated in place
    changed = {"version": 2, "new_field": True}
    storage.update_payload(record, changed, vector(1.0))

    # Then it has the new metadata, and the same address, type and weight
    assert read_record(storage, record) == replace(before, metadata=changed)
    assert read_weight(storage, record) == weight


async def test_an_updated_record_is_found_by_its_new_vector(
    storage: StorageAdapter,
) -> None:
    # Given two records, of which only the second is near the search
    moving = save_record(storage, "moving", near=vector(1.0))
    save_record(storage, "staying", near=vector(0.0, 0.9))
    search = vector(0.0, 1.0)
    assert await find_uris(storage, near=search) == ["staying", "moving"]

    # When the first is updated with exactly the vector that is searched for
    storage.update_payload(moving, {}, search)

    # Then it is found first
    assert read_vector(storage, moving) == search
    assert await find_uris(storage, near=search) == ["moving", "staying"]


def test_updating_an_unknown_record_is_an_error(storage: StorageAdapter) -> None:
    with pytest.raises(ValueError, match="No document with id=99999"):
        storage.update_payload(99999, {"x": 1}, vector())


# --- delete_by_uri ---


def test_deleting_a_uri_deletes_every_record_under_it(storage: StorageAdapter) -> None:
    # Given two chunks under one URI, and one under another
    chunks = [save_record(storage, "file:///doc.md") for _ in range(2)]
    save_record(storage, "file:///other.md")

    # When the first URI is deleted
    count = storage.delete_by_uri("file:///doc.md", "notes", "note")

    # Then nothing of its chunks is left, and the other record stays
    assert count == 2
    assert [count_parts(storage, chunk) for chunk in chunks] == [NOTHING] * 2
    assert [record.uri for record in read_records(storage)] == ["file:///other.md"]


@pytest.mark.parametrize(
    ("plugin", "record_type"), [("other", "note"), ("notes", "recipe")]
)
def test_deleting_a_uri_spares_other_plugins_and_record_types(
    storage: StorageAdapter, plugin: str, record_type: str
) -> None:
    # Given two records under one URI, of another plugin or another type
    save_record(storage, plugin="notes", record_type="note")
    spared = save_record(storage, plugin=plugin, record_type=record_type)

    # When only the first is meant
    count = storage.delete_by_uri("note://1", "notes", "note")

    # Then the other stays
    assert count == 1
    assert [record.id for record in read_records(storage)] == [spared]


def test_deleting_a_uri_with_nothing_under_it_deletes_nothing(
    storage: StorageAdapter,
) -> None:
    assert storage.delete_by_uri("file:///nonexistent.md", "notes", "note") == 0
