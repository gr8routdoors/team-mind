"""
SPEC-010 / STORY-001: TenantStorageManager and system.sqlite
SPEC-010 / STORY-002: Per-Tenant Database Lifecycle
"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from stored import find_uris, run_sql, save_record

from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager

LIST_TABLES = "SELECT name FROM sqlite_master WHERE type = 'table'"


def tenant_names(tenants: TenantStorageManager) -> list[str]:
    return [tenant["tenant_id"] for tenant in tenants.list_tenants()]


def has_opened_any(tenants: TenantStorageManager) -> bool:
    return Path(tenants.base_path, "tenants").exists()


async def is_open(storage: StorageAdapter) -> bool:
    try:
        await storage.count_vectors()
    except RuntimeError:
        return False
    return True


# --- STORY-001: system.sqlite and TenantStorageManager ---


def test_nothing_is_opened_before_it_is_initialized(tmp_path: Path) -> None:
    """AC-1: __init__ does not open any connections"""
    # Given a data folder that doesn't exist yet
    folder = tmp_path / "team-mind"

    # When a manager is made for it, then the folder still doesn't exist
    manager = TenantStorageManager(str(folder))
    assert not folder.exists()

    # And the manager can't be used yet
    with pytest.raises(RuntimeError, match="not initialized"):
        manager.list_tenants()


def test_initialize_creates_registered_plugins_table(
    tenants: TenantStorageManager,
) -> None:
    """
    AC-2: initialize() creates system.sqlite with required tables
    SPEC-006 / STORY-003 / AC-001: Table Created on Init
    """
    # Given an initialized manager
    # When its system database is inspected
    with closing(sqlite3.connect(Path(tenants.base_path, "system.sqlite"))) as system:
        tables = {name for (name,) in system.execute(LIST_TABLES)}

    # Then it has the plugins and the tenants, and no table for records
    assert tables == {"registered_plugins", "tenants"}


def test_the_default_tenant_is_there_from_the_start(
    tenants: TenantStorageManager,
) -> None:
    """AC-2: initialize() creates the default tenant"""
    assert tenant_names(tenants) == ["default"]


def test_tenants_and_plugins_are_still_there_after_a_restart(
    tenants: TenantStorageManager,
) -> None:
    """
    AC-2: initialize() is safe to call on an existing database
    AC-7: Plugin records are in system.sqlite
    """
    # Given a manager with a tenant and a plugin record, which is closed
    tenants.create_tenant("acme")
    tenants.save_plugin_record("my_plugin", "tool_provider", "my_module.MyPlugin")
    before = (tenants.list_tenants(), tenants.get_enabled_plugin_records())
    tenants.close()

    # When another one is initialized on the same folder
    restarted = TenantStorageManager(tenants.base_path)
    restarted.initialize()
    after = (restarted.list_tenants(), restarted.get_enabled_plugin_records())
    restarted.close()

    # Then it has the same tenants and plugins
    assert after == before
    assert [len(part) for part in after] == [2, 1]


def test_a_tenant_is_listed_with_its_metadata_and_age(
    tenants: TenantStorageManager,
) -> None:
    """
    AC-3: create_tenant adds a tenant, with its metadata
    AC-4: list_tenants
    """
    # Given a tenant with metadata, and one without
    tenants.create_tenant("acme", metadata={"region": "us-east"})
    tenants.create_tenant("bob")

    # When all are listed
    listed = tenants.list_tenants()

    # Then each has its own metadata, and says that it was created just now
    assert {tenant["tenant_id"]: tenant["metadata"] for tenant in listed} == {
        "default": None,
        "acme": {"region": "us-east"},
        "bob": None,
    }
    for tenant in listed:
        created = datetime.fromisoformat(tenant["created_at"]).replace(tzinfo=UTC)
        assert abs(datetime.now(UTC) - created) < timedelta(minutes=5)


def test_creating_a_tenant_again_changes_nothing(tenants: TenantStorageManager) -> None:
    """AC-3: create_tenant is idempotent"""
    # Given a tenant
    tenants.create_tenant("acme", metadata={"region": "us-east"})
    before = tenants.list_tenants()

    # When it is created again with other metadata, then it stays as it was
    tenants.create_tenant("acme", metadata={"region": "eu-west"})
    assert tenants.list_tenants() == before


def test_an_opened_tenant_is_kept_for_the_next_use(
    tenants: TenantStorageManager,
) -> None:
    """AC-5: get_adapter for a registered tenant"""
    assert tenants.get_adapter("default") is tenants.get_adapter("default")


async def test_the_tenant_unused_for_longest_makes_room(
    tenants: TenantStorageManager,
) -> None:
    """AC-6: LRU eviction"""
    # Given 64 open tenants, as many as there can be at once
    names = [f"tenant-{number}" for number in range(64)]
    for name in names:
        tenants.create_tenant(name)
    opened = {name: tenants.get_adapter(name) for name in names}
    assert all([await is_open(storage) for storage in opened.values()])

    # When the first is used again, and then one more is opened
    tenants.get_adapter("tenant-0")
    tenants.get_adapter("default")

    # Then the second is closed, because all others were used after it
    closed = [name for name, storage in opened.items() if not await is_open(storage)]
    assert closed == ["tenant-1"]

    # And it is opened again when it is needed
    assert await is_open(tenants.get_adapter("tenant-1"))


def test_an_unknown_plugin_can_be_neither_disabled_nor_deleted(
    tenants: TenantStorageManager,
) -> None:
    """AC-7: Plugin registry methods"""
    # Given a plugin record
    tenants.save_plugin_record("my_plugin", "tool_provider", "my_module.MyPlugin")

    # When another name is disabled or deleted, then the answer is no
    assert tenants.disable_plugin_record("nonexistent") is False
    assert tenants.delete_plugin_record("nonexistent") is False

    # And the record is still there
    [record] = tenants.get_enabled_plugin_records()
    assert record["plugin_name"] == "my_plugin"


async def test_closing_closes_every_tenant_and_the_system_database(
    tenants: TenantStorageManager, storage: StorageAdapter
) -> None:
    """AC-8: close()"""
    # Given two open tenants
    tenants.create_tenant("acme")
    opened = [storage, tenants.get_adapter("acme")]
    assert all([await is_open(each) for each in opened])

    # When the manager is closed, then so are both of them
    tenants.close()
    assert not any([await is_open(each) for each in opened])

    # And the manager can't be used any more
    with pytest.raises(RuntimeError, match="not initialized"):
        tenants.list_tenants()


# --- STORY-002: Per-Tenant Database Lifecycle ---


def test_a_tenants_database_is_made_when_it_is_first_opened(
    tenants: TenantStorageManager,
) -> None:
    """
    STORY-001 / AC-3: create_tenant does not create the tenant's folder
    STORY-001 / AC-5: get_adapter creates the folder and data.sqlite
    """
    # Given the default tenant and a new one, neither of them opened
    tenants.create_tenant("acme")
    assert not has_opened_any(tenants)

    # When the new one is opened, then only its database is made
    tenants.get_adapter("acme")
    folder = Path(tenants.base_path, "tenants")
    assert [child.name for child in folder.iterdir()] == ["acme"]
    assert (folder / "acme" / "data.sqlite").is_file()


async def test_a_tenant_has_to_be_created_before_it_is_opened(
    tenants: TenantStorageManager,
) -> None:
    """STORY-001 / AC-5: get_adapter raises ValueError for an unregistered tenant"""
    # Given a name that is no tenant's
    # When it is opened, then that is refused and nothing is made for it
    with pytest.raises(ValueError, match="'acme' is not registered"):
        tenants.get_adapter("acme")
    assert not has_opened_any(tenants)

    # And when it is created first, then it opens
    tenants.create_tenant("acme")
    assert await is_open(tenants.get_adapter("acme"))


def test_a_tenants_database_only_holds_its_records(storage: StorageAdapter) -> None:
    """
    STORY-001 / AC-9: StorageAdapter.initialize() creates no registered_plugins table
    """
    # Given a tenant's database
    # When its tables are inspected
    tables = {name for (name,) in run_sql(storage, LIST_TABLES)}

    # Then those for records are there, and those of the system aren't
    assert tables >= {"documents", "vec_documents", "doc_weights"}
    assert tables.isdisjoint({"registered_plugins", "tenants"})

    # And no record says whose it is, since the whole database is one tenant's
    columns = run_sql(storage, "SELECT name FROM pragma_table_info('documents')")
    assert ("uri",) in columns
    assert ("tenant_id",) not in columns


async def test_a_tenant_never_sees_the_records_of_another(
    tenants: TenantStorageManager,
) -> None:
    """STORY-008: search within a tenant's database is isolated"""
    # Given two tenants
    for name in ("alice", "bob"):
        tenants.create_tenant(name)
    alice, bob = tenants.get_adapter("alice"), tenants.get_adapter("bob")

    # When one of them saves a record
    record = await save_record(alice, "note://1")

    # Then only that one has it
    [found] = await alice.versions_at("note://1", "notes")
    assert found.id == record
    assert await find_uris(alice) == ["note://1"]
    assert await bob.versions_at("note://1", "notes") == []
    assert await find_uris(bob) == []
