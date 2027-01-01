"""Searches the records of several tenants, and ranks what it finds together."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Generic, NamedTuple, TypeVar

from team_mind_mcp.embedding import embed_text
from team_mind_mcp.json_types import JsonObject, JsonSchema
from team_mind_mcp.storage import (
    NO_FILTERS,
    SENT_TEXT,
    FoundRecord,
    NearRecord,
    RatedRecord,
    RecordStore,
    SearchFilters,
    Vector,
)
from team_mind_mcp.storage.interface import MOST_NEIGHBORS
from team_mind_mcp.storage.scoring import rank_by_meaning
from team_mind_mcp.tenant_manager import TenantStorageManager

logger = logging.getLogger(__name__)

T = TypeVar("T")

# How many of the nearest records are ranked for each one returned, so that
# a score can lift a record over nearer ones.
_RANKED_FOR_EACH_RESULT = 4

# The metadata that holds a whole text.
_FULL_TEXT_KEYS = (SENT_TEXT, "local_payload")

# The option of a search tool that says where to look.
TENANT_IDS_OPTION: JsonSchema = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Search these tenants only (default: all tenants).",
}

# The option of a search tool that keeps to records with certain metadata.
METADATA_FILTERS_OPTION: JsonSchema = {
    "type": "object",
    "additionalProperties": {"type": ["string", "number", "boolean"]},
    "description": (
        "Return only records whose metadata has each of these fields with exactly "
        "this value. Field names can hold letters, digits and underscores."
    ),
}


# --- Searching several tenants ---


class FromTenant(NamedTuple, Generic[T]):
    """Something that was found, with the tenant that has it."""

    tenant_id: str
    record: T


async def search_tenants(
    tenants: TenantStorageManager,
    query: str | None,
    *,
    limit: int,
    tenant_ids: list[str] | None = None,
    filters: SearchFilters = NO_FILTERS,
) -> list[JsonObject]:
    """The best records of several tenants, without the whole texts they hold.

    Args:
        tenants: The storage of every tenant.
        query: What the records should be about, or None to rank them by score.
        limit: How many records to return.
        tenant_ids: The tenants to search, or None for all of them.
        filters: What the records have in common.

    Raises:
        ValueError: The limit or a filter can't be used, or a tenant's search index is
            from an older version.
    """
    if limit < 0:
        raise ValueError("limit can't be negative")
    if query is None:
        results = await _search_by_score(tenants, tenant_ids, limit, filters)
    else:
        results = await _search_by_meaning(tenants, tenant_ids, query, limit, filters)
    return without_full_text(results)


async def _search_by_score(
    tenants: TenantStorageManager,
    tenant_ids: list[str] | None,
    limit: int,
    filters: SearchFilters,
) -> list[JsonObject]:
    """The records with the best scores, as a search tool shows them."""
    found = await ask_tenants(
        tenants,
        lambda records: records.find_best_rated(limit=limit, filters=filters),
        tenant_ids,
    )
    found.sort(key=lambda each: each.record.score_left, reverse=True)
    return [_show_rated(tenant_id, record) for tenant_id, record in found[:limit]]


async def _search_by_meaning(
    tenants: TenantStorageManager,
    tenant_ids: list[str] | None,
    query: str,
    limit: int,
    filters: SearchFilters,
) -> list[JsonObject]:
    """The records closest to a query, as a search tool shows them."""
    vector = await asyncio.to_thread(embed_text, query)
    outdated: list[RecordStore] = []

    async def search(records: RecordStore) -> list[NearRecord]:
        if await records.has_outdated_vectors():
            outdated.append(records)
            return []
        return await find_by_meaning(records, vector, limit=limit, filters=filters)

    found = await ask_tenants(tenants, search, tenant_ids)
    if outdated:
        raise ValueError(
            "The search index is from an older version of Team Mind. Run "
            "`team-mind-mcp reindex` once to rebuild it. Until then, records can "
            "only be ranked by their score."
        )
    found.sort(key=lambda each: rank_by_meaning(each.record))
    return [_show_near(tenant_id, record) for tenant_id, record in found[:limit]]


async def ask_tenants(
    tenants: TenantStorageManager,
    question: Callable[[RecordStore], Awaitable[Sequence[T]]],
    tenant_ids: list[str] | None = None,
) -> list[FromTenant[T]]:
    """Ask the same of several tenants' records, and put the answers together.

    Args:
        tenants: The storage of every tenant.
        question: What to ask of each tenant's records.
        tenant_ids: The tenants to ask, or None for all of them. One that doesn't exist
            holds nothing.

    Returns:
        Each thing that was found with its tenant's id, one tenant after the other.
        A tenant's records stay open until it has answered.

    Raises:
        Exception: Whatever went wrong with a tenant, if nothing was found. A tenant
            that fails is left out, with a warning, if another one has results.
    """
    if tenant_ids is None:
        tenant_ids = [tenant["tenant_id"] for tenant in tenants.list_tenants()]

    answers: list[FromTenant[T]] = []
    failures: list[Exception] = []
    for tenant_id in dict.fromkeys(tenant_ids):
        if not tenants.has_tenant(tenant_id):
            logger.warning("There is no tenant %r to query", tenant_id)
            continue
        try:
            with tenants.keep_open(tenant_id) as records:
                found = await question(records)
        except Exception as error:
            logger.warning("Tenant %r could not be queried: %s", tenant_id, error)
            failures.append(error)
            continue
        answers += [FromTenant(tenant_id, each) for each in found]
    if failures and not answers:
        raise failures[0]
    return answers


# --- Searching one tenant ---


async def find_by_meaning(
    records: RecordStore,
    vector: Vector,
    *,
    limit: int,
    filters: SearchFilters = NO_FILTERS,
) -> list[NearRecord]:
    """Find the records closest in meaning, with their scores taken into account.

    The nearest ones that pass the filters are found first, a few times as many as
    asked for. Each then ranks by its distance, less a part of its score.

    Args:
        records: The records of a tenant.
        vector: What the records should be about, as the numbers that stand for it.
        limit: How many records to return.
        filters: What the records have in common.

    Raises:
        ValueError: The limit is more than one search can find, or a filter's name has
            something else in it than letters, digits and underscores.
    """
    if limit > MOST_NEIGHBORS:
        raise ValueError(
            f"A search returns at most {MOST_NEIGHBORS} records, "
            f"so its limit can't be {limit}."
        )
    nearest = await records.find_nearest(
        vector,
        limit=min(limit * _RANKED_FOR_EACH_RESULT, MOST_NEIGHBORS),
        filters=filters,
    )
    return sorted(nearest, key=rank_by_meaning)[:limit]


# --- Showing what was found ---


def _show_near(tenant_id: str, record: NearRecord) -> JsonObject:
    """A record found by its meaning, as clients see it."""
    return {
        **_show(record),
        "score": record.distance,
        "usage_score": record.score,
        "final_rank": rank_by_meaning(record),
        "parent_id": record.parent_id,
        "tenant_id": tenant_id,
    }


def _show_rated(tenant_id: str, record: RatedRecord) -> JsonObject:
    """A record found by its score, as clients see it."""
    return {
        **_show(record),
        "usage_score": record.score,
        "weight_rank": record.score_left,
        "parent_id": record.parent_id,
        "tenant_id": tenant_id,
    }


def _show(record: FoundRecord) -> JsonObject:
    """What a record is, without how it ranks."""
    return {
        "id": record.id,
        "uri": record.uri,
        "plugin": record.plugin,
        "record_type": record.record_type,
        "metadata": record.metadata,
    }


def without_full_text(records: Sequence[Mapping[str, Any]]) -> list[JsonObject]:
    """Leave out the whole texts that some records keep with them.

    A list shows what was found. ``get_full_document`` returns a whole text.
    """
    return [
        {
            **record,
            "metadata": {
                key: value
                for key, value in record["metadata"].items()
                if key not in _FULL_TEXT_KEYS
            },
        }
        for record in records
    ]
