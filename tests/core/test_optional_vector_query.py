"""
SPEC-010 / STORY-005: Optional Vector Query, in the tool ``retrieve_documents``
"""

from typing import Any

import pytest
from stored import save_record
from tool_calls import ask

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
def retrieval(
    tenants: TenantStorageManager, registry: PluginRegistry
) -> DocumentRetrievalPlugin:
    return DocumentRetrievalPlugin(tenants, registry)


BY_CLOSENESS = ["match", "other match", "favorite"]
BY_SCORE = ["favorite", "other match", "match"]


@pytest.fixture
def records(storage: StorageAdapter) -> None:
    """Records that come in another order by score than by their text."""
    for uri, category, text, score in [
        ("other match", "news", "The match was a draw!", 1.0),
        ("favorite", "sports", "How to train", 2.0),
        ("match", "sports", "The match was a draw.", 0.0),
    ]:
        save_record(
            storage,
            uri,
            {"category": category},
            near=embed_text(text),
            starting_score=score,
        )


@pytest.mark.asyncio
@pytest.mark.usefixtures("records")
@pytest.mark.parametrize(
    ("options", "found"),
    [
        pytest.param({}, BY_CLOSENESS, id="by default"),
        pytest.param({"query_mode": "vector"}, BY_CLOSENESS, id="vector"),
        pytest.param({"query_mode": "weight"}, BY_SCORE, id="weight, text ignored"),
    ],
)
async def test_the_mode_says_what_records_are_ranked_by(
    retrieval: DocumentRetrievalPlugin, options: dict[str, str], found: list[str]
) -> None:
    # Given records whose scores and texts put them in a different order
    # When they are searched with a text, in one of the modes
    text = "The match was a draw."
    results = await ask(retrieval, "retrieve_documents", query_text=text, **options)

    # Then the mode decides which of the two counts
    assert [record["uri"] for record in results] == found


@pytest.mark.asyncio
@pytest.mark.usefixtures("records")
async def test_a_ranking_by_score_needs_no_text(
    retrieval: DocumentRetrievalPlugin,
) -> None:
    results = await ask(retrieval, "retrieve_documents", query_mode="weight")
    assert [record["uri"] for record in results] == BY_SCORE


@pytest.mark.asyncio
@pytest.mark.usefixtures("records")
@pytest.mark.parametrize(
    ("options", "found"),
    [
        ({"query_text": "The match was a draw."}, ["match", "favorite"]),
        ({"query_mode": "weight"}, ["favorite", "match"]),
    ],
)
async def test_both_modes_take_metadata_filters(
    retrieval: DocumentRetrievalPlugin, options: dict[str, str], found: list[str]
) -> None:
    # Given records of two categories
    # When only one category is asked for, then the other is left out
    sports = {"category": "sports"}
    results = await ask(
        retrieval, "retrieve_documents", metadata_filters=sports, **options
    )
    assert [record["uri"] for record in results] == found


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{}, {"query_mode": "vector"}])
async def test_a_search_by_closeness_needs_a_text(
    retrieval: DocumentRetrievalPlugin, options: dict[str, str]
) -> None:
    with pytest.raises(ValueError, match="query_text is required for vector mode"):
        await ask(retrieval, "retrieve_documents", **options)


def test_the_tool_declares_its_options(retrieval: DocumentRetrievalPlugin) -> None:
    # Given the tool as it is offered to a client
    [tool] = [t for t in retrieval.get_tools() if t.name == "retrieve_documents"]
    options: dict[str, dict[str, Any]] = tool.inputSchema["properties"]

    # Then it names both modes, takes filters, and can be called without a text
    assert options["query_mode"]["enum"] == ["vector", "weight"]
    assert options["metadata_filters"]["type"] == "object"
    assert options["query_text"]["type"] == "string"
    assert tool.inputSchema["required"] == []
