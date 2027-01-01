"""Rebuilds the vectors that search uses, from the records that are stored."""

from collections import Counter

from team_mind_mcp.embedding import embed_texts
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.toolkit import text_to_embed

_RECORDS_AT_A_TIME = 64


def reindex(
    tenant_manager: TenantStorageManager, registry: PluginRegistry
) -> tuple[int, Counter[str]]:
    """Give every record of every tenant a new vector.

    The text comes from the stored record, so no source is read again, and scores
    and ids stay. Work that is cut short can be started again.

    Args:
        tenant_manager: The storage of every tenant.
        registry: Knows the record types, which name the text to search by.

    Returns:
        How many records were rebuilt, and how many of each record type
        (``plugin:type``) keep the vector they had, because no registered plugin
        names their text.
    """
    rebuilt = 0
    skipped: Counter[str] = Counter()
    for tenant in tenant_manager.list_tenants():
        storage = tenant_manager.get_adapter(tenant["tenant_id"])
        in_tenant = _reindex_records(storage, registry)
        rebuilt += in_tenant.total()
        skipped += storage.count_vectors() - in_tenant
        storage.mark_vectors_current()
    return rebuilt, skipped


def _reindex_records(storage: StorageAdapter, registry: PluginRegistry) -> Counter[str]:
    """Rebuild what can be rebuilt in one tenant, and count it by record type."""
    rebuilt: Counter[str] = Counter()
    for spec in registry.get_record_type_catalog():
        if not spec.embed_source:
            continue
        last_id = 0
        while records := storage.read_records(
            spec.plugin, spec.name, after_id=last_id, limit=_RECORDS_AT_A_TIME
        ):
            vectors = embed_texts(
                [text_to_embed(record["metadata"], spec) or "" for record in records]
            )
            for record, vector in zip(records, vectors, strict=True):
                storage.replace_vector(record["id"], record["metadata"], vector)
            rebuilt[f"{spec.plugin}:{spec.name}"] += len(records)
            last_id = records[-1]["id"]
    return rebuilt
