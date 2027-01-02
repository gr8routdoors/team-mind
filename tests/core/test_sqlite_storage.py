"""
SPEC-010 / STORY-001: SqliteStorage and system.sqlite
SPEC-010 / STORY-002: Per-Tenant Database Lifecycle
"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from stored import find_uris, run_sql, save_record

from team_mind_mcp.storage import PluginRecord, StorageAdapter
from team_mind_mcp.storage.sqlite.data_file import DataFile
from team_mind_mcp.storage.sqlite.store import SqliteStorage

LIST_TABLES = "SELECT name FROM sqlite_master WHERE type = 'table'"
MY_PLUGIN = PluginRecord(
    name="my_plugin", plugin_type="tool_provider", module_path="my_module.MyPlugin"
)


def data_files(tenants: SqliteStorage) -> list[str]:
    """The files of the tenants that were opened, relative to the folder of all."""
    folder = Path(tenants.folder, "tenants")
    return [file.relative_to(folder).as_posix() for file in folder.glob("*/*.sqlite")]


async def is_open(storage: StorageAdapter) -> bool:
    try:
        await storage.count_vectors()
    except RuntimeError:
        return False
    return True


# --- STORY-001: system.sqlite and SqliteStorage ---


async def test_nothing_is_opened_before_it_is_asked_for(tmp_path: Path) -> None:
    """AC-1: The constructor does not open any connections"""
    # Given a data folder that doesn't exist yet
    folder = tmp_path / "team-mind"

    # When a storage is made for it, then the folder still doesn't exist
    tenants = SqliteStorage(str(folder))
    assert not folder.exists()

    # And the storage can't be used yet
    with pytest.raises(RuntimeError, match="not open"):
        await tenants.list_tenants()


def test_the_system_file_has_the_plugins_and_the_tenants(
    tenants: SqliteStorage,
) -> None:
    """
    AC-2: open() creates system.sqlite with required tables
    SPEC-006 / STORY-003 / AC-001: Table Created on Init
    """
    # Given an open storage
    # When its system file is inspected
    with closing(sqlite3.connect(Path(tenants.folder, "system.sqlite"))) as system:
        tables = {name for (name,) in system.execute(LIST_TABLES)}

    # Then it has the plugins and the tenants, and no table for records
    assert tables == {"registered_plugins", "tenants"}


async def test_the_default_tenant_is_there_from_the_start(
    tenants: SqliteStorage,
) -> None:
    """AC-2: open() creates the default tenant"""
    [tenant] = await tenants.list_tenants()
    assert tenant.tenant_id == "default"


async def test_tenants_and_plugins_are_still_there_after_a_restart(
    tenants: SqliteStorage,
) -> None:
    """
    AC-2: open() is safe to call on an existing database
    AC-7: Plugin records are in system.sqlite
    """
    # Given a storage with a tenant and a plugin record, which is closed
    await tenants.create_tenant("acme")
    await tenants.save_plugin(MY_PLUGIN)
    before = (await tenants.list_tenants(), await tenants.enabled_plugins())
    await tenants.close()

    # When another one is opened on the same folder
    restarted = SqliteStorage(tenants.folder)
    await restarted.open()
    after = (await restarted.list_tenants(), await restarted.enabled_plugins())
    await restarted.close()

    # Then it has the same tenants and plugins
    assert after == before
    assert [len(part) for part in after] == [2, 1]


async def test_a_tenant_is_listed_with_its_metadata_and_age(
    tenants: SqliteStorage,
) -> None:
    """
    AC-3: create_tenant adds a tenant, with its metadata
    AC-4: list_tenants
    """
    # Given a tenant with metadata, and one without
    await tenants.create_tenant("acme", metadata={"region": "us-east"})
    await tenants.create_tenant("bob")

    # When all are listed
    listed = await tenants.list_tenants()

    # Then each has its own metadata, and says that it was created just now
    assert {tenant.tenant_id: tenant.metadata for tenant in listed} == {
        "default": None,
        "acme": {"region": "us-east"},
        "bob": None,
    }
    for tenant in listed:
        created = datetime.fromisoformat(tenant.created_at).replace(tzinfo=UTC)
        assert abs(datetime.now(UTC) - created) < timedelta(minutes=5)


async def test_creating_a_tenant_again_changes_nothing(tenants: SqliteStorage) -> None:
    """AC-3: create_tenant is idempotent"""
    # Given a tenant
    await tenants.create_tenant("acme", metadata={"region": "us-east"})
    before = await tenants.list_tenants()

    # When it is created again with other metadata, then it stays as it was
    await tenants.create_tenant("acme", metadata={"region": "eu-west"})
    assert await tenants.list_tenants() == before


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The tenants whose files are opened during the test, in that order."""
    return remember_tenants(monkeypatch, "open")


@pytest.fixture
def closed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The tenants whose files are closed during the test, in that order."""
    return remember_tenants(monkeypatch, "close")


def remember_tenants(monkeypatch: pytest.MonkeyPatch, call: str) -> list[str]:
    """The tenants for whose files a method of ``DataFile`` is called from now on."""
    tenant_ids: list[str] = []
    method = getattr(DataFile, call)

    def call_and_remember(file: DataFile) -> None:
        tenant_ids.append(Path(file.path).parent.name)
        method(file)

    monkeypatch.setattr(DataFile, call, call_and_remember)
    return tenant_ids


async def test_an_opened_tenant_is_kept_for_the_next_use(
    tenants: SqliteStorage, opened: list[str]
) -> None:
    """AC-5: The file of a registered tenant is opened once"""
    await tenants.records_of("default")
    await tenants.records_of("default")
    assert opened == ["default"]


async def test_the_tenant_unused_for_longest_makes_room(
    tenants: SqliteStorage, opened: list[str], closed: list[str]
) -> None:
    """AC-6: LRU eviction"""
    # Given 64 open tenants, as many as there can be at once
    names = [f"tenant-{number}" for number in range(64)]
    for name in names:
        await tenants.create_tenant(name)
        await tenants.records_of(name)
    assert opened == names
    assert closed == []

    # When the first is used again, and then one more is opened
    first = await tenants.records_of("tenant-0")
    await tenants.records_of("default")

    # Then the second is closed, because all others were used after it
    assert closed == ["tenant-1"]
    opened.clear()
    assert await is_open(first)
    for name in names[2:]:
        await tenants.records_of(name)
    assert opened == []

    # And it is opened again when it is needed
    await tenants.records_of("tenant-1")
    assert opened == ["tenant-1"]


async def test_an_unknown_plugin_cannot_be_disabled(tenants: SqliteStorage) -> None:
    """AC-7: Plugin registry methods"""
    # Given a plugin record
    await tenants.save_plugin(MY_PLUGIN)

    # When another name is disabled, then the answer is no
    assert await tenants.disable_plugin("nonexistent") is False

    # And the record is still there
    assert await tenants.enabled_plugins() == [MY_PLUGIN]


async def test_closing_closes_every_tenant_and_the_system_database(
    tenants: SqliteStorage, closed: list[str]
) -> None:
    """AC-8: close()"""
    # Given two open tenants
    await tenants.create_tenant("acme")
    records = [await tenants.records_of(name) for name in ("default", "acme")]
    assert all([await is_open(each) for each in records])

    # When the storage is closed, then so are both of them
    await tenants.close()
    assert closed == ["default", "acme"]
    assert not any([await is_open(each) for each in records])

    # And the storage can't be used any more
    with pytest.raises(RuntimeError, match="not open"):
        await tenants.list_tenants()


# --- STORY-002: Per-Tenant Database Lifecycle ---


async def test_a_tenants_database_is_made_when_it_is_first_opened(
    tenants: SqliteStorage,
) -> None:
    """
    STORY-001 / AC-3: create_tenant does not create the tenant's folder
    STORY-001 / AC-5: records_of creates the folder and data.sqlite
    """
    # Given the default tenant and a new one, neither of them opened
    await tenants.create_tenant("acme")
    assert data_files(tenants) == []

    # When the new one is opened, then only its database is made
    await tenants.records_of("acme")
    assert data_files(tenants) == ["acme/data.sqlite"]


async def test_a_tenant_has_to_be_created_before_it_is_opened(
    tenants: SqliteStorage,
) -> None:
    """STORY-001 / AC-5: records_of raises ValueError for an unregistered tenant"""
    # Given a name that is no tenant's
    # When it is opened, then that is refused and nothing is made for it
    with pytest.raises(ValueError, match="'acme' is not registered"):
        await tenants.records_of("acme")
    assert data_files(tenants) == []

    # And when it is created first, then it opens
    await tenants.create_tenant("acme")
    assert await is_open(await tenants.records_of("acme"))


def test_a_tenants_database_only_holds_its_records(storage: StorageAdapter) -> None:
    """
    STORY-001 / AC-9: A tenant's file has no registered_plugins table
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
    tenants: SqliteStorage,
) -> None:
    """STORY-008: search within a tenant's database is isolated"""
    # Given two tenants
    for name in ("alice", "bob"):
        await tenants.create_tenant(name)
    alice, bob = await tenants.records_of("alice"), await tenants.records_of("bob")

    # When one of them saves a record
    record = await save_record(alice, "note://1")

    # Then only that one has it
    [found] = await alice.versions_at("note://1", "notes")
    assert found.id == record
    assert await find_uris(alice) == ["note://1"]
    assert await bob.versions_at("note://1", "notes") == []
    assert await find_uris(bob) == []
