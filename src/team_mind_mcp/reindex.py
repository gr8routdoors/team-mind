"""Rebuilds the vectors that search uses, from the records that are stored."""

from collections import Counter
from collections.abc import AsyncIterator

from team_mind_mcp.embedding import embed_in_background
from team_mind_mcp.plugins import RecordTypeSpec
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import RecordStore, RecordType, StoredRecord
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.toolkit import text_to_embed

_RECORDS_AT_A_TIME = 64


async def reindex(
    tenant_manager: TenantStorageManager, registry: PluginRegistry
) -> tuple[int, Counter[RecordType]]:
    """Give every record of every tenant a new vector.

    The text comes from the stored record, so no source is read again, and scores
    and ids stay. Work that is cut short can be started again.

    Args:
        tenant_manager: The storage of every tenant.
        registry: Knows the record types, which name the text to search by.

    Returns:
        How many records were rebuilt, and how many of each record type keep the
        vector they had, because no registered plugin names their text.
    """
    rebuilt = 0
    skipped: Counter[RecordType] = Counter()
    for tenant in tenant_manager.list_tenants():
        with tenant_manager.keep_open(tenant["tenant_id"]) as records:
            in_tenant = await _reindex_tenant(records, registry)
            rebuilt += in_tenant.total()
            skipped += await records.count_vectors() - in_tenant
            await records.mark_vectors_current()
    return rebuilt, skipped


async def _reindex_tenant(
    records: RecordStore, registry: PluginRegistry
) -> Counter[RecordType]:
    """Rebuild what can be rebuilt in one tenant, and count it by record type."""
    rebuilt: Counter[RecordType] = Counter()
    for spec in registry.get_record_type_catalog():
        if spec.embed_source:
            record_type = RecordType(spec.plugin, spec.name)
            async for group in _in_groups(records.each_record(record_type)):
                await _reindex_group(records, group, spec)
                rebuilt[record_type] += len(group)
    return rebuilt


async def _in_groups(
    records: AsyncIterator[StoredRecord],
) -> AsyncIterator[list[StoredRecord]]:
    """Put records together in groups that are embedded at once."""
    group: list[StoredRecord] = []
    async for record in records:
        group.append(record)
        if len(group) == _RECORDS_AT_A_TIME:
            yield group
            group = []
    if group:
        yield group


async def _reindex_group(
    records: RecordStore, group: list[StoredRecord], spec: RecordTypeSpec
) -> None:
    """Give some records of one type a new vector each."""
    texts = [text_to_embed(record.metadata, spec) or "" for record in group]
    for record, vector in zip(group, await embed_in_background(texts), strict=True):
        await records.replace_vector(record, vector)
