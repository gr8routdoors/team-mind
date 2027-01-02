"""
SPEC-004 / STORY-003: Provide Feedback MCP Tool
SPEC-010 / STORY-007: Feedback in Each Tenant
"""

from typing import Any

import pytest
from looking_inside import read_weight
from stored import save_parent, save_record
from tool_calls import ask

from team_mind_mcp.feedback import FeedbackPlugin
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import RecordKey, RecordStore
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage

PAGE = "file:///page.md"


@pytest.fixture
def feedback(storage: SqliteStorage) -> FeedbackPlugin:
    return FeedbackPlugin(storage)


@pytest.fixture
async def record(records: RecordStore) -> int:
    """A record of ``PAGE`` in the default tenant that nobody rated yet."""
    return await save_record(records, PAGE)


async def rate(
    plugin: FeedbackPlugin, doc_id: float, signal: float, **options: Any
) -> Any:
    return await ask(
        plugin, "provide_feedback", doc_id=doc_id, signal=signal, **options
    )


async def list_feedback(
    plugin: FeedbackPlugin, uri: str = PAGE, **options: Any
) -> list[dict[str, Any]]:
    """The feedback that is listed for a URI, in the default tenant unless stated."""
    where = {"tenant_id": "default", **options}
    return await ask(plugin, "list_feedback", uri=uri, **where)


def test_both_tools_are_offered(
    registry: PluginRegistry, feedback: FeedbackPlugin
) -> None:
    """
    AC-001: Tool Registered
    """
    # Given the feedback plugin is registered
    registry.register(feedback)

    # When a client asks for the tools, then each says that it has to know the tenant
    required = {
        tool.name: tool.inputSchema["required"] for tool in registry.get_all_tools()
    }
    assert required == {
        "provide_feedback": ["doc_id", "signal", "tenant_id"],
        "list_feedback": ["uri", "tenant_id"],
    }


@pytest.mark.parametrize(
    ("signals", "score"),
    [
        pytest.param([3], 3.0, id="AC-002 promoted"),
        pytest.param([2, -2], 0.0, id="AC-003 promoted and demoted"),
        pytest.param([-5], -5.0, id="AC-003 demoted"),
    ],
)
async def test_a_rating_moves_the_score(
    records: SqliteRecordStore,
    feedback: FeedbackPlugin,
    record: int,
    signals: list[int],
    score: float,
) -> None:
    """
    AC-002: Positive Feedback Increases Score
    AC-003: Negative Feedback Decreases Score
    """
    # Given an unrated record
    # When it is rated
    answers = [await rate(feedback, record, signal) for signal in signals]

    # Then the last answer has its new score, and that is what is stored
    assert answers[-1]["usage_score"] == score
    assert read_weight(records, record).usage_score == score


@pytest.mark.parametrize("signal", [10, 6, -6, 2.5])
async def test_a_signal_outside_the_range_is_refused(
    records: SqliteRecordStore, feedback: FeedbackPlugin, record: int, signal: float
) -> None:
    """
    AC-004: Signal Clamped to Range
    """
    # Given an unrated record
    before = read_weight(records, record)

    # When it is rated with a signal that isn't a whole number from -5 to 5
    with pytest.raises(ValueError, match="Signal must be an integer from -5 to"):
        await rate(feedback, record, signal)

    # Then nothing changes
    assert read_weight(records, record) == before


async def test_a_whole_number_may_be_written_with_a_decimal_point(
    records: SqliteRecordStore, feedback: FeedbackPlugin, record: int
) -> None:
    # Given a client that writes all numbers with a decimal point
    # When it rates a record
    answer = await rate(feedback, float(record), 3.0)

    # Then the rating counts, and the answer names the record by its usual id
    assert answer["usage_score"] == 3.0
    assert repr(answer["doc_id"]) == repr(record)
    assert read_weight(records, record).usage_score == 3.0


async def test_a_record_that_does_not_exist_cannot_be_rated(
    feedback: FeedbackPlugin,
) -> None:
    """
    AC-005: Nonexistent Doc ID Errors
    """
    with pytest.raises(ValueError, match="No weight entry for doc_id=99999"):
        await rate(feedback, 99999, 1)


async def test_the_reason_is_kept_with_the_rating(
    feedback: FeedbackPlugin, record: int
) -> None:
    """
    AC-006: Reason Stored
    """
    # Given a record that is rated with a reason
    answer = await rate(feedback, record, 1, reason="very helpful")
    assert answer["reason"] == "very helpful"

    # When the feedback is listed, then it says what was rated, how and why
    [kept] = await list_feedback(feedback)
    assert kept.pop("created_at")
    assert kept == {
        "doc_id": record,
        "uri": PAGE,
        "plugin": "notes",
        "record_type": "note",
        "signal": 1,
        "tombstone": None,
        "reason": "very helpful",
    }


async def test_a_rating_counts_as_an_access(
    records: SqliteRecordStore, feedback: FeedbackPlugin, record: int
) -> None:
    """
    AC-007: Last Accessed Updated
    """
    # Given a record that was never accessed
    assert read_weight(records, record).last_accessed is None

    # When it is rated, then the time of that is stored
    answer = await rate(feedback, record, 1)
    weight = read_weight(records, record)
    assert weight.last_accessed == answer["last_accessed"]
    assert answer["last_accessed"] >= weight.created_at

    # And the answer has nothing more in it than the score that comes of it
    assert answer == {
        "doc_id": record,
        "usage_score": 1.0,
        "signal_count": 1,
        "tombstoned": False,
        "last_accessed": weight.last_accessed,
    }


async def test_each_feedback_is_kept_newest_first(
    feedback: FeedbackPlugin, record: int
) -> None:
    # Given a record rated with a reason, then hidden, then shown without one
    await rate(feedback, record, 4, reason="right")
    await rate(feedback, record, 0, reason="outdated", tombstone=True)
    await rate(feedback, record, 0, reason="", tombstone=False)

    # When the feedback is listed, whole and up to a limit
    everything = await list_feedback(feedback)
    newest = await list_feedback(feedback, limit=1)

    # Then each one is there with what was said, the last one first
    assert [(e["signal"], e["tombstone"], e["reason"]) for e in everything] == [
        (0, False, None),
        (0, True, "outdated"),
        (4, None, "right"),
    ]
    assert newest == everything[:1]


async def test_refused_feedback_is_not_kept(
    records: RecordStore, feedback: FeedbackPlugin
) -> None:
    # Given a document whose text is in a segment, so that it can't be rated itself
    parent = await save_parent(records, PAGE)

    # When it is rated
    with pytest.raises(ValueError, match="No weight entry"):
        await rate(feedback, parent, 1, reason="good")

    # Then nothing is kept
    assert await list_feedback(feedback) == []


async def test_feedback_outlives_its_record(
    records: RecordStore, feedback: FeedbackPlugin, record: int
) -> None:
    # Given a rated record
    await rate(feedback, record, -5, reason="wrong")

    # When the record is deleted
    assert await records.delete(RecordKey(PAGE, "notes", "note")) == 1

    # Then what was said about it can still be read
    [kept] = await list_feedback(feedback)
    assert (kept["doc_id"], kept["reason"]) == (record, "wrong")


async def test_an_address_that_nothing_is_stored_at_has_no_feedback(
    feedback: FeedbackPlugin,
) -> None:
    # Given no records
    # When the feedback on an address inside a folder is listed, then there is none
    assert await list_feedback(feedback, "file:///notes/missing.md#part") == []


async def test_feedback_is_found_under_the_uri_as_it_is_stored(
    records: RecordStore, feedback: FeedbackPlugin
) -> None:
    # Given a rated record whose URI an older version stored as it was given
    uri = "file:///my page.md"
    await rate(feedback, await save_record(records, uri), 2, reason="right")

    # When the feedback is listed with that spelling, then it is found
    listed = await list_feedback(feedback, uri)
    assert [entry["reason"] for entry in listed] == ["right"]


async def test_feedback_stays_in_the_tenant_that_it_names(
    storage: SqliteStorage,
    records: SqliteRecordStore,
    feedback: FeedbackPlugin,
    record: int,
) -> None:
    # Given a record in another tenant with the same id and URI
    await storage.create_tenant("acme")
    acme = await storage.records_of("acme")
    assert await save_record(acme, PAGE) == record

    # When each is rated, the default tenant's without naming it
    await rate(feedback, record, 5, tenant_id="acme", reason="in acme")
    await rate(feedback, record, 2, reason="in the default one")

    # Then each has its own score
    assert read_weight(acme, record).usage_score == 5.0
    assert read_weight(records, record).usage_score == 2.0

    # And its own reasons
    for tenant_id, reason in (("acme", "in acme"), ("default", "in the default one")):
        listed = await list_feedback(feedback, tenant_id=tenant_id)
        assert [entry["reason"] for entry in listed] == [reason]


async def test_a_record_of_another_tenant_cannot_be_rated(
    storage: SqliteStorage,
    records: SqliteRecordStore,
    feedback: FeedbackPlugin,
    record: int,
) -> None:
    # Given a tenant that has no record
    await storage.create_tenant("acme")

    # When the default tenant's record is rated there, then that is refused
    with pytest.raises(ValueError, match="No weight entry"):
        await rate(feedback, record, 1, tenant_id="acme")
    assert read_weight(records, record).signal_count == 0

    # And so is any feedback in a tenant that doesn't exist
    with pytest.raises(ValueError, match="missing"):
        await rate(feedback, record, 1, tenant_id="missing")
    with pytest.raises(ValueError, match="missing"):
        await list_feedback(feedback, tenant_id="missing")
