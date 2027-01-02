"""
SPEC-010 / STORY-003: Ingestion Pipeline Routing

An ingestion is for one tenant, and everything it stores goes to that one's records.
"""

from pathlib import Path
from typing import Any

import pytest
from looking_inside import NOTHING, count_parts, read_records
from stand_ins import StandInProcessor
from stored import save_record

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage


@pytest.mark.parametrize(
    ("options", "tenant_id"),
    [
        pytest.param({}, "default", id="the default one"),
        pytest.param({"tenant_id": "known"}, "known", id="one that exists"),
        pytest.param({"tenant_id": "new"}, "new", id="one that is created"),
    ],
)
async def test_a_processor_gets_the_records_of_the_tenant(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    storage: SqliteStorage,
    page: Path,
    options: dict[str, Any],
    tenant_id: str,
) -> None:
    # Given a tenant besides the default one, and a processor
    await storage.create_tenant("known")
    processor = StandInProcessor()
    registry.register(processor, semantic_types=["*"])

    # When a page is ingested for a tenant
    await pipeline.ingest([page.as_uri()], **options)

    # Then the processor is given that tenant and its records
    [received] = processor.received
    assert received.tenant_id == tenant_id
    saved = await save_record(received.records, "note://1")
    records = await storage.records_of(tenant_id)
    assert [record.id for record in read_records(records)] == [saved]

    # And it is the only tenant that was created, if it wasn't there
    listed = {tenant.tenant_id for tenant in await storage.list_tenants()}
    assert listed == {"default", "known", tenant_id}


@pytest.mark.usefixtures("markdown")
async def test_each_tenant_has_a_copy_of_its_own(
    pipeline: IngestionPipeline,
    storage: SqliteStorage,
    records: SqliteRecordStore,
    page: Path,
) -> None:
    # Given a page
    uri = page.as_uri()

    for tenant_id in ("first", "second"):
        # When it is ingested for one tenant after the other
        outcome = await pipeline.ingest([uri], tenant_id=tenant_id)

        # Then it is new to each, and the events name the tenant
        assert outcome.stored_uris == [uri]
        assert [event.tenant_id for event in outcome.events] == [tenant_id] * 2

    # And both have all of it, while the default tenant has nothing
    for tenant_id in ("first", "second"):
        stored = read_records(await storage.records_of(tenant_id))
        assert [record.uri for record in stored] == [uri, f"{uri}#chunk-0"]
    assert count_parts(records) == NOTHING
