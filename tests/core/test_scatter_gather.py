"""
SPEC-010 / STORY-006: Cross-Tenant Scatter-Gather

Tests for TenantStorageManager.query_across_tenants.
"""

import json
import logging
import sqlite3
from pathlib import Path
from typing import ClassVar

import pytest
from unittest.mock import MagicMock, patch

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.server import RecordTypeSpec
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.server import IngestProcessor, PluginRegistry
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.embedding import embed_text


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_manager(tmp_path):
    mgr = TenantStorageManager(str(tmp_path / "mind"))
    mgr.initialize()
    return mgr


# ---------------------------------------------------------------------------
# AC-1: Single tenant — results have tenant_id injected
# ---------------------------------------------------------------------------

def test_single_tenant_results_have_tenant_id_injected(tmp_path):
    """query_across_tenants injects tenant_id into each result dict."""
    mgr = make_manager(tmp_path)

    fake_results = [
        {"id": 1, "uri": "doc1", "final_rank": 0.5},
        {"id": 2, "uri": "doc2", "final_rank": 0.8},
    ]

    def query_fn(adapter):
        return list(fake_results)

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=["default"],
    )

    assert len(results) == 2
    assert all(r["tenant_id"] == "default" for r in results)
    mgr.close()


# ---------------------------------------------------------------------------
# AC-2: Multiple tenants — merged and sorted by final_rank ascending
# ---------------------------------------------------------------------------

def test_multiple_tenants_merged_sorted_ascending_by_final_rank(tmp_path):
    """Results from multiple tenants are merged and sorted by final_rank ascending."""
    mgr = make_manager(tmp_path)
    mgr.create_tenant("t1")
    mgr.create_tenant("t2")

    def query_fn(adapter):
        # Use adapter identity to return different results per tenant
        if "t1" in adapter.db_path:
            return [{"id": 10, "uri": "a", "final_rank": 0.9}]
        else:
            return [{"id": 20, "uri": "b", "final_rank": 0.3}]

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=["t1", "t2"],
    )

    assert len(results) == 2
    # Ascending: lower final_rank first
    assert results[0]["final_rank"] == 0.3
    assert results[1]["final_rank"] == 0.9
    mgr.close()


# ---------------------------------------------------------------------------
# AC-3: Multiple tenants — merged and sorted by weight_rank descending
# ---------------------------------------------------------------------------

def test_multiple_tenants_sorted_descending_by_weight_rank(tmp_path):
    """Results are sorted by weight_rank descending when sort_descending=True."""
    mgr = make_manager(tmp_path)
    mgr.create_tenant("t1")
    mgr.create_tenant("t2")

    def query_fn(adapter):
        if "t1" in adapter.db_path:
            return [{"id": 1, "uri": "doc-a", "weight_rank": 2.5}]
        else:
            return [
                {"id": 2, "uri": "doc-b", "weight_rank": 4.0},
                {"id": 3, "uri": "doc-c", "weight_rank": 1.0},
            ]

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="weight_rank",
        sort_descending=True,
        tenant_ids=["t1", "t2"],
    )

    assert len(results) == 3
    # Descending: higher weight_rank first
    assert results[0]["weight_rank"] == 4.0
    assert results[1]["weight_rank"] == 2.5
    assert results[2]["weight_rank"] == 1.0
    mgr.close()


# ---------------------------------------------------------------------------
# AC-4: tenant_ids parameter limits queried tenants
# ---------------------------------------------------------------------------

def test_tenant_ids_limits_which_tenants_are_queried(tmp_path):
    """When tenant_ids is specified, only those tenants are queried."""
    mgr = make_manager(tmp_path)
    mgr.create_tenant("included")
    mgr.create_tenant("excluded")

    queried_tenants = []

    def query_fn(adapter):
        queried_tenants.append(adapter.db_path)
        return [{"id": 1, "final_rank": 0.5}]

    mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=["default", "included"],
    )

    # "excluded" tenant should not be queried
    assert not any("excluded" in p for p in queried_tenants)
    assert any("included" in p for p in queried_tenants)
    mgr.close()


# ---------------------------------------------------------------------------
# AC-5: tenant_ids=None queries all registered tenants
# ---------------------------------------------------------------------------

def test_tenant_ids_none_queries_all_tenants(tmp_path):
    """When tenant_ids is None, all registered tenants are queried."""
    mgr = make_manager(tmp_path)
    mgr.create_tenant("t1")
    mgr.create_tenant("t2")

    queried_tenants = []

    def query_fn(adapter):
        queried_tenants.append(adapter.db_path)
        return []

    mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=None,
    )

    # All 3 tenants (default + t1 + t2) should have been queried
    assert len(queried_tenants) == 3
    mgr.close()


# ---------------------------------------------------------------------------
# AC-6: Tenant with no matching docs contributes no results
# ---------------------------------------------------------------------------

def test_tenant_with_empty_results_contributes_nothing(tmp_path):
    """A tenant that returns an empty list contributes no results to the merge."""
    mgr = make_manager(tmp_path)
    mgr.create_tenant("empty-tenant")
    mgr.create_tenant("full-tenant")

    def query_fn(adapter):
        if "empty-tenant" in adapter.db_path:
            return []
        else:
            return [{"id": 1, "uri": "doc", "final_rank": 0.4}]

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=["empty-tenant", "full-tenant"],
    )

    assert len(results) == 1
    assert results[0]["uri"] == "doc"
    mgr.close()


# ---------------------------------------------------------------------------
# AC-7: sort_descending=False puts lower values first
# ---------------------------------------------------------------------------

def test_sort_descending_false_puts_lower_values_first(tmp_path):
    """sort_descending=False (ascending) means lower sort_key values appear first."""
    mgr = make_manager(tmp_path)

    def query_fn(adapter):
        return [
            {"id": 3, "final_rank": 0.7},
            {"id": 1, "final_rank": 0.1},
            {"id": 2, "final_rank": 0.4},
        ]

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=["default"],
    )

    ranks = [r["final_rank"] for r in results]
    assert ranks == sorted(ranks)  # ascending
    assert ranks[0] == 0.1
    mgr.close()


# ---------------------------------------------------------------------------
# AC-8: sort_descending=True puts higher values first
# ---------------------------------------------------------------------------

def test_sort_descending_true_puts_higher_values_first(tmp_path):
    """sort_descending=True (descending) means higher sort_key values appear first."""
    mgr = make_manager(tmp_path)

    def query_fn(adapter):
        return [
            {"id": 1, "weight_rank": 1.0},
            {"id": 2, "weight_rank": 3.5},
            {"id": 3, "weight_rank": 2.2},
        ]

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="weight_rank",
        sort_descending=True,
        tenant_ids=["default"],
    )

    ranks = [r["weight_rank"] for r in results]
    assert ranks == sorted(ranks, reverse=True)  # descending
    assert ranks[0] == 3.5
    mgr.close()


# ---------------------------------------------------------------------------
# AC-9: Results missing sort_key go to the end
# ---------------------------------------------------------------------------

def test_results_missing_sort_key_go_to_end_ascending(tmp_path):
    """Results without the sort_key are placed at the end (ascending sort)."""
    mgr = make_manager(tmp_path)

    def query_fn(adapter):
        return [
            {"id": 1, "uri": "no-rank"},  # no final_rank
            {"id": 2, "uri": "ranked", "final_rank": 0.5},
        ]

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=["default"],
    )

    # The ranked result should come first; missing key goes last
    assert results[0]["uri"] == "ranked"
    assert results[-1]["uri"] == "no-rank"
    mgr.close()


def test_results_missing_sort_key_go_to_end_descending(tmp_path):
    """Results without the sort_key are placed at the end (descending sort)."""
    mgr = make_manager(tmp_path)

    def query_fn(adapter):
        return [
            {"id": 1, "uri": "no-rank"},  # no weight_rank
            {"id": 2, "uri": "ranked", "weight_rank": 2.0},
        ]

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="weight_rank",
        sort_descending=True,
        tenant_ids=["default"],
    )

    assert results[0]["uri"] == "ranked"
    assert results[-1]["uri"] == "no-rank"
    mgr.close()


# ---------------------------------------------------------------------------
# AC-10: Tenant that fails get_adapter is skipped silently
# ---------------------------------------------------------------------------

def test_failed_get_adapter_tenant_is_skipped_silently(tmp_path, caplog):
    """A tenant that fails get_adapter is skipped and a warning is logged."""
    mgr = make_manager(tmp_path)
    mgr.create_tenant("good-tenant")
    # "bad-tenant" is not registered — get_adapter will raise ValueError

    def query_fn(adapter):
        return [{"id": 1, "final_rank": 0.3}]

    with caplog.at_level(logging.WARNING, logger="team_mind_mcp.tenant_manager"):
        results = mgr.query_across_tenants(
            query_fn=query_fn,
            sort_key="final_rank",
            sort_descending=False,
            tenant_ids=["good-tenant", "bad-tenant"],
        )

    # Only the good tenant's result is returned
    assert len(results) == 1
    assert all(r["tenant_id"] == "good-tenant" for r in results)

    # A warning should have been logged for the bad tenant
    assert any("bad-tenant" in record.message for record in caplog.records)
    mgr.close()


# ---------------------------------------------------------------------------
# AC-11: tenant_id is injected into every result dict from every tenant
# ---------------------------------------------------------------------------

def test_tenant_id_injected_correctly_for_each_tenant(tmp_path):
    """Each result dict has the correct tenant_id for the tenant it came from."""
    mgr = make_manager(tmp_path)
    mgr.create_tenant("tenant-a")
    mgr.create_tenant("tenant-b")

    def query_fn(adapter):
        if "tenant-a" in adapter.db_path:
            return [{"id": 1, "final_rank": 0.2}]
        elif "tenant-b" in adapter.db_path:
            return [{"id": 2, "final_rank": 0.6}]
        return []

    results = mgr.query_across_tenants(
        query_fn=query_fn,
        sort_key="final_rank",
        sort_descending=False,
        tenant_ids=["tenant-a", "tenant-b"],
    )

    assert len(results) == 2
    result_by_rank = {r["final_rank"]: r for r in results}
    assert result_by_rank[0.2]["tenant_id"] == "tenant-a"
    assert result_by_rank[0.6]["tenant_id"] == "tenant-b"
    mgr.close()


# ---------------------------------------------------------------------------
# What the search tools rely on
# ---------------------------------------------------------------------------


@pytest.fixture
def two_tenants(tenants):
    """The tenants "acme" and "globex", with a note each, besides the default one."""
    for number, tenant_id in enumerate(["acme", "globex"], start=1):
        tenants.create_tenant(tenant_id)
        tenants.get_adapter(tenant_id).save_payload(
            uri=f"note://{tenant_id}",
            metadata={"kind": "note"},
            vector=[0.1 * number] * 768,
            plugin="notes",
            record_type="note",
            initial_score=float(number),
        )
    return tenants


def _best(manager, **options):
    """The tenants of the notes with the highest scores, best first."""
    found = manager.query_across_tenants(
        lambda storage: storage.retrieve_by_weight(limit=10),
        sort_key="weight_rank",
        sort_descending=True,
        **options,
    )
    return [record["tenant_id"] for record in found]


def test_the_limit_counts_the_merged_results(two_tenants):
    assert _best(two_tenants) == ["globex", "acme"]
    assert _best(two_tenants, limit=1) == ["globex"]
    assert _best(two_tenants, limit=0) == []


def test_a_tenant_named_twice_is_queried_once(two_tenants):
    assert _best(two_tenants, tenant_ids=["acme", "acme"]) == ["acme"]


def test_a_negative_limit_is_refused(two_tenants):
    with pytest.raises(ValueError, match="limit"):
        _best(two_tenants, limit=-1)


def test_a_query_that_is_wrong_is_an_error_rather_than_no_results(two_tenants):
    with pytest.raises(ValueError, match="Invalid metadata filter key"):
        two_tenants.query_across_tenants(
            lambda storage: storage.retrieve_by_weight(metadata_filters={"a b": "c"})
        )


def test_a_damaged_tenant_does_not_stop_the_others(two_tenants, caplog):
    # Given a tenant whose data file is not a database
    damaged = Path(two_tenants.base_path, "tenants", "damaged")
    damaged.mkdir()
    (damaged / "data.sqlite").write_text("This is not a database. " * 100)
    two_tenants.create_tenant("damaged")

    # When all tenants are queried
    found = _best(two_tenants)

    # Then the others answer, and the log names the one that didn't
    assert found == ["globex", "acme"]
    assert "'damaged'" in caplog.text

    # And asking for it alone is an error
    with pytest.raises(sqlite3.DatabaseError):
        _best(two_tenants, tenant_ids=["damaged"])


def test_a_damaged_tenant_is_an_error_when_nothing_was_found(two_tenants):
    # Given a tenant that can't be read, next to one that holds nothing
    damaged = Path(two_tenants.base_path, "tenants", "damaged")
    damaged.mkdir()
    (damaged / "data.sqlite").write_text("This is not a database. " * 100)
    two_tenants.create_tenant("damaged")

    # When both are queried, then "nothing found" would be misleading
    with pytest.raises(sqlite3.DatabaseError):
        _best(two_tenants, tenant_ids=["default", "damaged"])


def test_an_adapter_in_use_is_not_closed(two_tenants, monkeypatch):
    # Given room for only one open adapter, and work that uses one
    monkeypatch.setattr("team_mind_mcp.tenant_manager._MAX_OPEN_ADAPTERS", 1)
    with two_tenants.keep_open("acme") as in_use:
        # When all tenants are queried, and then one of them is opened
        found = _best(two_tenants)
        two_tenants.get_adapter("globex")

        # Then the adapter in use still works
        assert found == ["globex", "acme"]
        assert in_use.retrieve_by_weight(limit=1)

    # And once the work is done, opening another tenant closes it
    two_tenants.get_adapter("default")
    with pytest.raises(RuntimeError, match="not initialized"):
        in_use.retrieve_by_weight(limit=1)


class _SearchesInBetween(IngestProcessor):
    """Stores a note, but only after others have searched and opened a tenant."""

    name = "slow"
    record_types: ClassVar = [
        RecordTypeSpec(name="slow_note", description="", schema={"type": "object"})
    ]

    def __init__(self, manager):
        self._manager = manager

    async def process_bundle(self, bundle):
        _best(self._manager)
        self._manager.create_tenant("new")
        self._manager.get_adapter("new")
        bundle.storage.save_payload(
            uri=bundle.uris[0],
            metadata={},
            vector=[0.0] * 768,
            plugin=self.name,
            record_type="slow_note",
        )
        return []


@pytest.mark.asyncio
async def test_a_search_during_an_ingestion_does_not_break_it(two_tenants, monkeypatch):
    # Given room for only one open adapter, and an ingestion that takes a while
    monkeypatch.setattr("team_mind_mcp.tenant_manager._MAX_OPEN_ADAPTERS", 1)
    registry = PluginRegistry()
    registry.register(_SearchesInBetween(two_tenants), semantic_types=["*"])
    pipeline = IngestionPipeline(registry, tenant_manager=two_tenants)

    # When a search visits the other tenants in the meantime
    bundle = await pipeline.ingest(
        ["note://slow"], tenant_id="acme", contents={"note://slow": "text"}
    )

    # Then the ingestion still stores its note
    assert bundle.plugin_errors == {}
    stored = two_tenants.get_adapter("acme").lookup_existing_docs(
        "note://slow", "slow", "slow_note"
    )
    assert len(stored) == 1


@pytest.fixture
def ranked_notes(tenants):
    """Four notes, "1" being the best, with their ranks alternating by tenant."""
    query_vector = embed_text("question")
    tenants.create_tenant("acme")
    for rank in [3, 1, 4, 2]:
        tenants.get_adapter("acme" if rank % 2 else "default").save_payload(
            uri=f"note://{rank}",
            metadata={"color": "red" if rank == 3 else "blue", "rank": rank},
            vector=[value + 0.01 * rank for value in query_vector],
            plugin="notes",
            record_type="early" if rank <= 2 else "late",
            initial_score=10.0 - rank,
        )
    return tenants


async def _search(manager, tool, **arguments):
    """The numbers of the notes that a search tool finds, best first."""
    plugin = (
        MarkdownPlugin(manager)
        if tool == "semantic_search"
        else DocumentRetrievalPlugin(manager, PluginRegistry())
    )
    [answer] = await plugin.call_tool(tool, arguments)
    return [int(found["uri"][-1]) for found in json.loads(answer.text)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "how"),
    [
        ("semantic_search", {"query": "question"}),
        ("semantic_search", {}),
        ("retrieve_documents", {"query_mode": "vector", "query_text": "question"}),
        ("retrieve_documents", {"query_mode": "weight"}),
    ],
)
async def test_the_search_tools_rank_across_tenants(ranked_notes, tool, how):
    # When a tool searches every tenant, then the ranks count, not the tenants
    assert await _search(ranked_notes, tool, **how) == [1, 2, 3, 4]

    # And the limit counts what is found in all of them
    assert await _search(ranked_notes, tool, **how, limit=3) == [1, 2, 3]

    # And a tenant can be singled out
    assert await _search(ranked_notes, tool, **how, tenant_ids=["acme"]) == [1, 3]

    # And only records with certain metadata can be asked for
    blue = await _search(ranked_notes, tool, **how, metadata_filters={"color": "blue"})
    assert blue == [1, 2, 4]
    both = {"color": "blue", "rank": 2}
    assert await _search(ranked_notes, tool, **how, metadata_filters=both) == [2]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", [{"query": "question"}, {}])
async def test_a_search_can_be_kept_to_a_record_type(ranked_notes, how):
    options = {"record_types": ["late"], "limit": 2.0}
    assert await _search(ranked_notes, "semantic_search", **how, **options) == [3, 4]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", [{"query": "question"}, {}])
@pytest.mark.parametrize(
    ("value", "found"),
    [(1, [1, 2]), (1.0, [1, 2]), (True, [3]), (False, []), ("1", [4]), ("[1]", [])],
)
async def test_a_filter_tells_types_apart(tenants, how, value, found):
    # Given notes whose field looks alike but differs in type
    values = [1, 1.0, True, "1", [1], 0]
    for number, stored in enumerate(values, start=1):
        tenants.get_adapter("default").save_payload(
            uri=f"note://{number}",
            metadata={"value": stored},
            vector=embed_text("question"),
            plugin="notes",
            record_type="note",
            initial_score=10.0 - number,
        )

    # When a search asks for a value, then only the same type matches
    filters = {"value": value}
    numbers = await _search(tenants, "semantic_search", **how, metadata_filters=filters)
    assert sorted(numbers) == found


@pytest.mark.asyncio
async def test_an_empty_query_is_an_error(ranked_notes):
    with pytest.raises(ValueError, match="query is empty"):
        await _search(ranked_notes, "semantic_search", query=" ")
    with pytest.raises(ValueError, match="query_text is required"):
        await _search(ranked_notes, "retrieve_documents", query_text=" ")
