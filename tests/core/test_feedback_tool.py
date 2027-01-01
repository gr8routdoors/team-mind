"""
SPEC-004 / STORY-003: Provide Feedback MCP Tool
"""

import json

import pytest

from team_mind_mcp.feedback import FeedbackPlugin
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
def manager_with_doc(tmp_path):
    """Creates TenantStorageManager with one document in default tenant."""
    mgr = TenantStorageManager(str(tmp_path / "mind"))
    mgr.initialize()
    adapter = mgr.get_adapter("default")
    doc_id = adapter.save_payload(
        uri="file:///test.md",
        metadata={"text": "hello"},
        vector=[0.1] * 768,
        plugin="test_plugin",
        record_type="test_type",
    )
    yield mgr, adapter, doc_id
    mgr.close()


async def list_feedback(plugin: FeedbackPlugin, **options) -> list[dict]:
    """The feedback that the tool lists, in the default tenant unless stated."""
    [reply] = await plugin.call_tool(
        "list_feedback", {"tenant_id": "default", **options}
    )
    return json.loads(reply.text)


def test_feedback_tool_registered(manager_with_doc):
    """
    AC-001: Tool Registered
    """
    mgr, _, _ = manager_with_doc
    plugin = FeedbackPlugin(mgr)
    registry = PluginRegistry()
    registry.register(plugin)

    tools = registry.get_all_tools()
    tool_names = [t.name for t in tools]
    assert "provide_feedback" in tool_names


@pytest.mark.asyncio
async def test_positive_feedback_increases_score(manager_with_doc):
    """
    AC-002: Positive Feedback Increases Score
    """
    mgr, _, doc_id = manager_with_doc
    plugin = FeedbackPlugin(mgr)

    response = await plugin.call_tool(
        "provide_feedback", {"doc_id": doc_id, "signal": 3}
    )
    result = json.loads(response[0].text)

    assert result["usage_score"] == 3.0


@pytest.mark.asyncio
async def test_negative_feedback_decreases_score(manager_with_doc):
    """
    AC-003: Negative Feedback Decreases Score
    """
    mgr, _, doc_id = manager_with_doc
    plugin = FeedbackPlugin(mgr)

    # First give +2
    await plugin.call_tool("provide_feedback", {"doc_id": doc_id, "signal": 2})
    # Then -2
    response = await plugin.call_tool(
        "provide_feedback", {"doc_id": doc_id, "signal": -2}
    )
    result = json.loads(response[0].text)

    assert result["usage_score"] == 0.0


@pytest.mark.asyncio
async def test_signal_clamped_to_range(manager_with_doc):
    """
    AC-004: Signal Clamped to Range
    """
    mgr, _, doc_id = manager_with_doc
    plugin = FeedbackPlugin(mgr)

    with pytest.raises(ValueError, match="Signal must be an integer from -5 to"):
        await plugin.call_tool("provide_feedback", {"doc_id": doc_id, "signal": 10})


@pytest.mark.asyncio
async def test_nonexistent_doc_errors(manager_with_doc):
    """
    AC-005: Nonexistent Doc ID Errors
    """
    mgr, _, _ = manager_with_doc
    plugin = FeedbackPlugin(mgr)

    with pytest.raises(ValueError, match="No weight entry for doc_id=99999"):
        await plugin.call_tool("provide_feedback", {"doc_id": 99999, "signal": 1})


@pytest.mark.asyncio
async def test_reason_stored(manager_with_doc):
    """
    AC-006: Reason Stored
    """
    mgr, _, doc_id = manager_with_doc
    plugin = FeedbackPlugin(mgr)

    response = await plugin.call_tool(
        "provide_feedback",
        {"doc_id": doc_id, "signal": 1, "reason": "very helpful"},
    )
    result = json.loads(response[0].text)

    assert result["reason"] == "very helpful"
    assert result["usage_score"] == 1.0

    [kept] = await list_feedback(plugin, uri="file:///test.md")
    assert kept.pop("created_at")
    assert kept == {
        "doc_id": doc_id,
        "uri": "file:///test.md",
        "plugin": "test_plugin",
        "record_type": "test_type",
        "signal": 1,
        "tombstone": None,
        "reason": "very helpful",
    }


@pytest.mark.asyncio
async def test_each_feedback_is_kept_newest_first(manager_with_doc):
    # Given a record rated with a reason, then hidden, then shown without one
    mgr, _, doc_id = manager_with_doc
    plugin = FeedbackPlugin(mgr)
    for feedback in (
        {"signal": 4, "reason": "right"},
        {"signal": 0, "reason": "outdated", "tombstone": True},
        {"signal": 0, "reason": "", "tombstone": False},
    ):
        await plugin.call_tool("provide_feedback", {"doc_id": doc_id, **feedback})

    # When the feedback is listed, whole and up to a limit
    everything = await list_feedback(plugin, uri="file:///test.md")
    newest = await list_feedback(plugin, uri="file:///test.md", limit=1)

    # Then each one is there with what was said, the last one first
    assert [(e["signal"], e["tombstone"], e["reason"]) for e in everything] == [
        (0, False, None),
        (0, True, "outdated"),
        (4, None, "right"),
    ]
    assert newest == everything[:1]


@pytest.mark.asyncio
async def test_refused_feedback_is_not_kept(manager_with_doc):
    # Given a document whose text is in a segment, so that it can't be rated itself
    mgr, adapter, _ = manager_with_doc
    plugin = FeedbackPlugin(mgr)
    parent = adapter.save_parent("file:///parent.md", "p", "source")

    # When it is rated
    with pytest.raises(ValueError, match="No weight entry"):
        await plugin.call_tool(
            "provide_feedback", {"doc_id": parent, "signal": 1, "reason": "good"}
        )

    # Then nothing is kept
    assert await list_feedback(plugin, uri="file:///parent.md") == []


@pytest.mark.asyncio
async def test_feedback_outlives_its_record(manager_with_doc):
    # Given a rated record
    mgr, adapter, doc_id = manager_with_doc
    plugin = FeedbackPlugin(mgr)
    await plugin.call_tool(
        "provide_feedback", {"doc_id": doc_id, "signal": -5, "reason": "wrong"}
    )

    # When the record is deleted
    adapter.delete_by_uri("file:///test.md", "test_plugin", "test_type")

    # Then what was said about it can still be read
    [kept] = await list_feedback(plugin, uri="file:///test.md")
    assert (kept["doc_id"], kept["reason"]) == (doc_id, "wrong")


@pytest.mark.asyncio
async def test_feedback_is_found_under_the_uri_as_it_is_stored(manager_with_doc):
    # Given a rated record whose URI an older version stored as it was given
    mgr, adapter, _ = manager_with_doc
    uri = "file:///my page.md"
    doc_id = adapter.save_payload(uri, {}, [0.1] * 768, "p", "t")
    adapter.update_weight(doc_id, 2, reason="right")

    # When the feedback is listed with that spelling
    listed = await list_feedback(FeedbackPlugin(mgr), uri=uri)

    # Then it is found
    assert [entry["reason"] for entry in listed] == ["right"]


@pytest.mark.asyncio
async def test_feedback_is_kept_in_its_tenant(manager_with_doc):
    # Given a record in the default tenant that is rated, and another tenant
    mgr, _, doc_id = manager_with_doc
    mgr.create_tenant("other")
    plugin = FeedbackPlugin(mgr)
    await plugin.call_tool("provide_feedback", {"doc_id": doc_id, "signal": 1})

    # When the feedback is listed in the other tenant, and in one that is missing
    # Then the one has none, and the other is refused
    assert await list_feedback(plugin, uri="file:///test.md", tenant_id="other") == []
    with pytest.raises(ValueError, match="missing"):
        await list_feedback(plugin, uri="file:///test.md", tenant_id="missing")


@pytest.mark.asyncio
async def test_last_accessed_updated(manager_with_doc):
    """
    AC-007: Last Accessed Updated
    """
    mgr, adapter, doc_id = manager_with_doc
    plugin = FeedbackPlugin(mgr)

    await plugin.call_tool("provide_feedback", {"doc_id": doc_id, "signal": 1})

    with adapter._conn:
        row = adapter._conn.execute(
            "SELECT last_accessed FROM doc_weights WHERE doc_id = ?",
            (doc_id,),
        ).fetchone()

    assert row[0] is not None
