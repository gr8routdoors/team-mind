"""
SPEC-010 / STORY-003: Ingestion Pipeline Routing

An ingestion is for one tenant, and everything it stores goes into that one's storage.
"""

from pathlib import Path
from typing import Any

import pytest
from stand_ins import StandInProcessor
from stored import NOTHING, count_parts, read_records

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "tenant_id"),
    [
        pytest.param({}, "default", id="the default one"),
        pytest.param({"tenant_id": "known"}, "known", id="one that exists"),
        pytest.param({"tenant_id": "new"}, "new", id="one that is created"),
    ],
)
async def test_a_processor_gets_the_storage_of_the_tenant(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    tenants: TenantStorageManager,
    page: Path,
    options: dict[str, Any],
    tenant_id: str,
) -> None:
    # Given a tenant besides the default one, and a processor
    tenants.create_tenant("known")
    processor = StandInProcessor()
    registry.register(processor, semantic_types=["*"])

    # When a page is ingested for a tenant
    bundle = await pipeline.ingest([page.as_uri()], **options)

    # Then the processor is given that tenant and its storage
    [received] = processor.received
    assert received.tenant_id == tenant_id
    assert received.storage is tenants.get_adapter(tenant_id)
    assert bundle is not None
    assert bundle.tenant_id == tenant_id

    # And it is the only tenant that was created, if it wasn't there
    listed = {tenant["tenant_id"] for tenant in tenants.list_tenants()}
    assert listed == {"default", "known", tenant_id}


@pytest.mark.asyncio
@pytest.mark.usefixtures("markdown")
async def test_each_tenant_has_a_copy_of_its_own(
    pipeline: IngestionPipeline,
    tenants: TenantStorageManager,
    storage: StorageAdapter,
    page: Path,
) -> None:
    # Given a page
    uri = page.as_uri()

    for tenant_id in ("first", "second"):
        # When it is ingested for one tenant after the other
        bundle = await pipeline.ingest([uri], tenant_id=tenant_id)

        # Then it is new to each, and the events name the tenant
        assert bundle is not None
        assert bundle.stored_uris == [uri]
        assert [event.tenant_id for event in bundle.events] == [tenant_id] * 2

    # And both have all of it, while the default tenant has nothing
    for tenant_id in ("first", "second"):
        records = read_records(tenants.get_adapter(tenant_id))
        assert [record.uri for record in records] == [uri, f"{uri}#chunk-0"]
    assert count_parts(storage) == NOTHING
