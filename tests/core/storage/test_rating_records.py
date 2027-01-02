"""
What a store makes of the feedback on a record.

SPEC-004 / STORY-003: Provide Feedback
SPEC-007 / STORY-003: Starting Score
"""

import pytest
from stored import (
    find_all,
    find_uris,
    hide,
    is_just_now,
    rate,
    save_parent,
    save_record,
    show,
)

from team_mind_mcp.storage import (
    Feedback,
    FeedbackEntry,
    RecordKey,
    RecordNotFoundError,
    RecordStore,
)

PAGE = "file:///page.md"


# --- The score ---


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
    records: RecordStore, signals: list[int], average: float
) -> None:
    # Given a record without a starting score
    record = await save_record(records)

    # When it is rated
    answers = [await rate(records, record, signal) for signal in signals]

    # Then its score is the average, and each rating is counted
    assert answers[-1].score == pytest.approx(average)
    assert answers[-1].ratings == len(signals)

    # And that is what a search finds
    [found] = await find_all(records)
    assert found.score == answers[-1].score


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
    records: RecordStore, starting_score: float, signals: list[int], expected: float
) -> None:
    # Given a record with a starting score
    record = await save_record(records, starting_score=starting_score)

    # When it is rated
    answers = [await rate(records, record, signal) for signal in signals]

    # Then the score holds both
    assert answers[-1].score == pytest.approx(expected)
    assert answers[-1].ratings == len(signals)


@pytest.mark.parametrize("signals", [[-5], [0], [1], [5], [5, 1], [-5, 5, 3]])
async def test_equal_feedback_never_puts_a_reliable_record_behind(
    records: RecordStore, signals: list[int]
) -> None:
    # Given a record with a starting score and one without
    reliable = await save_record(records, "reliable", starting_score=0.8)
    unknown = await save_record(records, "unknown")

    # When both get the same feedback
    # Then the reliable one is never the lower of the two
    for signal in signals:
        higher = await rate(records, reliable, signal)
        lower = await rate(records, unknown, signal)
        assert higher.score >= lower.score


# --- Hiding ---


async def test_hiding_and_showing_a_record_leave_its_score_alone(
    records: RecordStore,
) -> None:
    # Given a rated record
    record = await save_record(records)
    rated = await rate(records, record, 4)

    # When it is hidden, then no search finds it, and its score is as it was
    hidden = await hide(records, record)
    assert (hidden.score, hidden.ratings, hidden.hidden) == (rated.score, 1, True)
    assert await find_uris(records) == []
    assert await find_all(records) == []

    # And when it is rated while it is hidden, then it stays hidden
    assert (await rate(records, record, 2)).hidden

    # And when it is shown again, then it is found with the score it has by now
    shown = await show(records, record)
    assert (shown.score, shown.ratings, shown.hidden) == (3.0, 2, False)
    [found] = await find_all(records)
    assert found.score == 3.0


async def test_a_record_can_be_rated_and_hidden_in_one_call(
    records: RecordStore,
) -> None:
    record = await save_record(records)

    both = await records.add_feedback(record, Feedback(signal=-5, hidden=True))

    assert (both.score, both.ratings, both.hidden) == (-5.0, 1, True)


# --- What can't be rated ---


async def test_what_has_no_score_cannot_be_rated(records: RecordStore) -> None:
    # Given a document that only holds its segments
    document = await save_parent(records, PAGE)

    # When it is rated, or a record that isn't there, then that is refused
    for record_id in (document, 9999):
        with pytest.raises(RecordNotFoundError, match=str(record_id)):
            await rate(records, record_id, 1)

    # And nothing is kept of it
    assert await records.feedback_at([PAGE], limit=5) == []


# --- The log ---


async def test_each_call_is_kept_newest_first(records: RecordStore) -> None:
    # Given a segment that is rated with a reason, then hidden, then shown
    parent = await save_parent(records, PAGE)
    segment = await save_record(records, f"{PAGE}#1", parent_id=parent)
    await rate(records, segment, 4, reason="right")
    await hide(records, segment)
    await show(records, segment)

    # When the feedback on the document is listed, whole and up to a limit
    everything = await records.feedback_at([PAGE], limit=5)
    newest = await records.feedback_at([PAGE], limit=1)

    # Then each call is there under the document's URI, the last one first
    said = [(entry.signal, entry.hidden, entry.reason) for entry in everything]
    assert said == [(0, False, None), (0, True, None), (4, None, "right")]
    assert newest == everything[:1]
    assert newest == [
        FeedbackEntry(
            record_id=segment,
            uri=PAGE,
            plugin="notes",
            record_type="note",
            signal=0,
            hidden=False,
            reason=None,
            created_at=newest[0].created_at,
        )
    ]

    # And it says when that was
    assert is_just_now(newest[0].created_at)

    # And the URI of the segment finds the same
    assert await records.feedback_at([f"{PAGE}#1"], limit=5) == everything


async def test_feedback_is_listed_for_each_spelling_of_a_uri(
    records: RecordStore,
) -> None:
    # Given records under two spellings of a URI, and one under another URI
    spellings = ["file:///my page.md", "file:///my%20page.md"]
    for uri in [*spellings, "file:///other.md"]:
        await rate(records, await save_record(records, uri), 1, reason=uri)

    # When the feedback on both spellings is listed, then that on the other isn't there
    listed = await records.feedback_at(spellings, limit=5)
    assert [entry.reason for entry in listed] == spellings[::-1]


async def test_feedback_outlives_its_record(records: RecordStore) -> None:
    # Given a rated record that is deleted
    record = await save_record(records, PAGE)
    await rate(records, record, -5, reason="wrong")
    assert await records.delete(RecordKey(PAGE, "notes", "note")) == 1

    # When the feedback is listed, then what was said about it is still there
    [kept] = await records.feedback_at([PAGE], limit=5)
    assert (kept.record_id, kept.reason) == (record, "wrong")
