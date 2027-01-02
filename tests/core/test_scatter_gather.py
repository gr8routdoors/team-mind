"""
SPEC-010 / STORY-006: Cross-Tenant Scatter-Gather
SPEC-010 / STORY-007: MCP Tools Across Tenants
"""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from files import write_file
from stand_ins import StandInProcessor, open_record_type
from stored import ANY_VECTOR, find_uris, save_parent, save_record
from tool_calls import ask

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.plugins import IngestionBundle, IngestionEvent
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.search import ask_tenants, search_tenants
from team_mind_mcp.storage import (
    RatedRecord,
    RecordStore,
    SearchFilters,
    StorageAdapter,
)
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
async def ranked_notes(tenants: TenantStorageManager) -> TenantStorageManager:
    """Four notes, ``note://1`` being the best by its score and for "question".

    "acme" has the first and the third, the default tenant the others, and "empty"
    has none.
    """
    for tenant_id in ("acme", "empty"):
        tenants.create_tenant(tenant_id)
    question = embed_text("question")
    for rank in (3, 1, 4, 2):
        await save_record(
            tenants.get_adapter("acme" if rank % 2 else "default"),
            f"note://{rank}",
            {"color": "red" if rank == 3 else "blue", "rank": rank},
            near=[value + 0.01 * rank for value in question],
            record_type="early" if rank <= 2 else "late",
            starting_score=5.0 - rank,
        )
    return tenants


async def find_best(
    tenants: TenantStorageManager,
    *,
    tenant_ids: list[str] | None = None,
    limit: int = 10,
) -> list[tuple[str, str]]:
    """The tenant and URI of the records with the highest scores, best first."""
    found = await search_tenants(tenants, None, limit=limit, tenant_ids=tenant_ids)
    return [(record["tenant_id"], record["uri"]) for record in found]


BEST_FIRST = [
    ("acme", "note://1"),
    ("default", "note://2"),
    ("acme", "note://3"),
    ("default", "note://4"),
]


# --- STORY-006: Cross-Tenant Scatter-Gather ---


async def test_the_results_of_all_tenants_are_merged(
    ranked_notes: TenantStorageManager,
) -> None:
    """
    AC-1, AC-11: Each result names the tenant that it came from
    AC-3: Results are merged, the highest score first
    AC-5: Without tenant_ids, every tenant is queried
    AC-6: A tenant without results adds none
    """
    # Given notes of two tenants whose ranks alternate, and an empty tenant
    # When all are queried, then the ranks decide, and the limit counts them together
    assert await find_best(ranked_notes) == BEST_FIRST
    assert await find_best(ranked_notes, limit=1) == BEST_FIRST[:1]
    assert await find_best(ranked_notes, limit=0) == []


async def test_only_the_named_tenants_are_queried(
    ranked_notes: TenantStorageManager,
) -> None:
    """
    AC-4: tenant_ids limits which tenants are queried
    """
    # Given notes of two tenants
    # When one is named, even twice, then its notes are found, each once
    found = await find_best(ranked_notes, tenant_ids=["acme", "acme"])
    assert found == [("acme", "note://1"), ("acme", "note://3")]


async def test_a_tenant_that_does_not_exist_is_left_out(
    ranked_notes: TenantStorageManager, caplog: pytest.LogCaptureFixture
) -> None:
    """
    AC-10: A tenant that can't be opened is skipped with a warning
    """
    # Given a tenant that exists
    # When it is queried with one that doesn't
    found = await find_best(ranked_notes, tenant_ids=["missing", "acme"])

    # Then its notes are found, and the log names the other
    assert found == [("acme", "note://1"), ("acme", "note://3")]
    assert "There is no tenant 'missing'" in caplog.text


async def test_a_negative_limit_is_refused(ranked_notes: TenantStorageManager) -> None:
    with pytest.raises(ValueError, match="limit can't be negative"):
        await find_best(ranked_notes, limit=-1)


async def test_a_query_that_is_wrong_is_an_error_rather_than_no_results(
    ranked_notes: TenantStorageManager,
) -> None:
    with pytest.raises(ValueError, match="Invalid metadata filter key"):
        await search_tenants(
            ranked_notes, None, limit=10, filters=SearchFilters(metadata={"a b": "c"})
        )


@pytest.fixture
def damaged(tenants: TenantStorageManager) -> str:
    """The id of a tenant whose data file is not a database."""
    tenants.create_tenant("damaged")
    folder = Path(tenants.base_path, "tenants", "damaged")
    folder.mkdir()
    write_file(folder / "data.sqlite", "This is not a database. " * 100)
    return "damaged"


async def test_a_damaged_tenant_does_not_stop_the_others(
    ranked_notes: TenantStorageManager, damaged: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Given a tenant whose data file is not a database
    # When all tenants are queried, then the others answer, and the log names it
    assert await find_best(ranked_notes) == BEST_FIRST
    assert repr(damaged) in caplog.text

    # And if they have nothing, or aren't asked, then finding nothing is an error
    for tenant_ids in (["empty", damaged], [damaged]):
        with pytest.raises(sqlite3.DatabaseError):
            await find_best(ranked_notes, tenant_ids=tenant_ids)


@pytest.fixture
def room_for_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep only one tenant's storage open, unless more are in use."""
    monkeypatch.setattr("team_mind_mcp.tenant_manager._MAX_OPEN_ADAPTERS", 1)


@pytest.mark.usefixtures("room_for_one")
async def test_storage_in_use_is_not_closed(ranked_notes: TenantStorageManager) -> None:
    # Given work that uses one tenant's storage
    with ranked_notes.keep_open("acme") as in_use:
        # When all tenants are queried, and then another is opened
        found = await find_best(ranked_notes)
        ranked_notes.get_adapter("default")

        # Then the storage in use still works
        assert found == BEST_FIRST
        assert len(await in_use.find_best_rated(limit=10)) == 2

    # And once the work is done, opening another tenant closes it
    ranked_notes.get_adapter("empty")
    with pytest.raises(RuntimeError, match="not initialized"):
        await in_use.find_best_rated(limit=10)


class SlowProcessor(StandInProcessor):
    """Stores a note, but only after others have searched and opened a tenant."""

    def __init__(self, tenants: TenantStorageManager) -> None:
        super().__init__("slow", record_types=[open_record_type("note")])
        self._tenants = tenants

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        await find_best(self._tenants)
        self._tenants.create_tenant("new")
        self._tenants.get_adapter("new")
        assert bundle.storage
        await save_record(bundle.storage, bundle.uris[0], plugin=self.name)
        return []


@pytest.mark.usefixtures("room_for_one")
async def test_a_search_during_an_ingestion_does_not_break_it(
    ranked_notes: TenantStorageManager,
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
) -> None:
    # Given an ingestion that takes a while
    registry.register(SlowProcessor(ranked_notes), semantic_types=["*"])

    # When a search visits the other tenants in the meantime
    bundle = await pipeline.ingest(
        ["note://slow"], tenant_id="acme", contents={"note://slow": "text"}
    )

    # Then the ingestion still stores its note
    assert bundle
    assert bundle.plugin_errors == {}
    stored = await find_uris(
        ranked_notes.get_adapter("acme"), ANY_VECTOR, plugins=["slow"]
    )
    assert stored == ["note://slow"]


# --- STORY-007: MCP Tools Across Tenants ---


async def search(
    tenants: TenantStorageManager, tool: str, **arguments: Any
) -> list[int]:
    """The numbers of the notes that a search tool finds, best first."""
    plugin = (
        MarkdownPlugin(tenants)
        if tool == "semantic_search"
        else DocumentRetrievalPlugin(tenants, PluginRegistry())
    )
    found = await ask(plugin, tool, **arguments)
    return [int(record["uri"].removeprefix("note://")) for record in found]


@pytest.mark.parametrize(
    ("tool", "how"),
    [
        ("semantic_search", {"query": "question"}),
        ("semantic_search", {}),
        ("retrieve_documents", {"query_mode": "vector", "query_text": "question"}),
        ("retrieve_documents", {"query_mode": "weight"}),
    ],
)
async def test_the_search_tools_rank_across_tenants(
    ranked_notes: TenantStorageManager, tool: str, how: dict[str, str]
) -> None:
    """
    STORY-006 / AC-2, AC-3: Results are merged, by final_rank or by weight_rank
    STORY-006 / AC-7: For final_rank, lower values come first
    STORY-006 / AC-8: For weight_rank, higher ones do
    """
    # Given notes of two tenants whose ranks alternate
    # When a tool searches every tenant, then the ranks count, not the tenants
    assert await search(ranked_notes, tool, **how) == [1, 2, 3, 4]

    # And the limit counts what is found in all of them
    assert await search(ranked_notes, tool, **how, limit=3) == [1, 2, 3]

    # And a tenant can be singled out
    assert await search(ranked_notes, tool, **how, tenant_ids=["acme"]) == [1, 3]

    # And only records with certain metadata can be asked for
    blue = await search(ranked_notes, tool, **how, metadata_filters={"color": "blue"})
    assert blue == [1, 2, 4]
    both = {"color": "blue", "rank": 2}
    assert await search(ranked_notes, tool, **how, metadata_filters=both) == [2]


@pytest.mark.parametrize(
    ("how", "ranks"),
    [
        ({"query": "question"}, ["score", "usage_score", "final_rank"]),
        ({}, ["usage_score", "weight_rank"]),
    ],
)
async def test_a_result_shows_the_record_its_ranks_and_its_tenant(
    ranked_notes: TenantStorageManager, how: dict[str, str], ranks: list[str]
) -> None:
    """
    STORY-006 / AC-1: Each result names the tenant that it came from
    """
    # When the notes are searched
    best, *_ = await ask(MarkdownPlugin(ranked_notes), "semantic_search", **how)

    # Then a client sees these fields, in this order
    record = {
        "id": 2,
        "uri": "note://1",
        "plugin": "notes",
        "record_type": "early",
        "metadata": {"color": "blue", "rank": 1},
    }
    assert list(best) == [*record, *ranks, "parent_id", "tenant_id"]
    assert best.items() >= record.items()
    assert (best["parent_id"], best["tenant_id"]) == (None, "acme")

    # And the rank is the distance less a tenth of the score, or the score
    expected = best["score"] - 0.4 if how else 4
    assert best["usage_score"] == 4
    assert best[ranks[-1]] == pytest.approx(expected, abs=1e-4)


@pytest.mark.parametrize("how", [{"query": "question"}, {}])
async def test_a_segment_is_shown_with_its_documents_id(
    tenants: TenantStorageManager, how: dict[str, str]
) -> None:
    """SPEC-011 / STORY-004: A search gives the id of each segment's document"""
    # Given a document with a segment
    storage = tenants.get_adapter("default")
    document = await save_parent(storage, "file:///page.md")
    await save_record(storage, "file:///page.md#1", parent_id=document)

    # When the tenants are searched, then the segment leads to its document
    [segment] = await ask(MarkdownPlugin(tenants), "semantic_search", **how)
    assert segment["parent_id"] == document


async def test_a_tenant_stays_open_until_it_has_answered(
    ranked_notes: TenantStorageManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SPEC-013 / STORY-002: A question to several tenants may wait for other work"""
    # Given room for a single open tenant
    monkeypatch.setattr("team_mind_mcp.tenant_manager._MAX_OPEN_ADAPTERS", 1)

    # When a question opens another tenant before it asks for the records
    async def find_after_other_work(records: RecordStore) -> list[RatedRecord]:
        ranked_notes.get_adapter("default")
        return await records.find_best_rated(limit=10)

    found = await ask_tenants(ranked_notes, find_after_other_work, ["acme"])

    # Then the records can still be read
    assert len(found) == 2


@pytest.mark.parametrize("how", [{"query": "question"}, {}])
async def test_a_search_can_be_kept_to_a_record_type(
    ranked_notes: TenantStorageManager, how: dict[str, str]
) -> None:
    # Given two late notes, behind two early ones
    # When late ones are asked for, with a limit as JSON may write it
    options = {"record_types": ["late"], "limit": 2.0}
    found = await search(ranked_notes, "semantic_search", **how, **options)

    # Then the early ones take no places
    assert found == [3, 4]


@pytest.mark.parametrize("how", [{"query": "question"}, {}])
@pytest.mark.parametrize(
    ("value", "found"),
    [(1, [1, 2]), (1.0, [1, 2]), (True, [3]), (False, []), ("1", [4]), ("[1]", [])],
)
async def test_a_filter_tells_types_apart(
    tenants: TenantStorageManager,
    storage: StorageAdapter,
    how: dict[str, str],
    value: str | float,
    found: list[int],
) -> None:
    # Given notes with a field whose values look alike but differ in type
    for number, stored in enumerate([1, 1.0, True, "1", [1], 0], start=1):
        await save_record(storage, f"note://{number}", {"value": stored})

    # When a search asks for a value, then only the same type matches
    numbers = await search(
        tenants, "semantic_search", **how, metadata_filters={"value": value}
    )
    assert sorted(numbers) == found


@pytest.mark.parametrize(
    ("tool", "query", "error"),
    [
        ("semantic_search", {"query": " "}, "query is empty"),
        ("retrieve_documents", {"query_text": " "}, "query_text is required"),
    ],
)
async def test_an_empty_query_is_an_error(
    ranked_notes: TenantStorageManager, tool: str, query: dict[str, str], error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        await search(ranked_notes, tool, **query)
