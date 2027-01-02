"""
The tenants of a store, and the plugins that were added to Team Mind.

SPEC-006 / STORY-003: Plugin State Persistence
SPEC-010 / STORY-001, STORY-002: Tenants and Plugins in One Storage
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest
from stored import find_uris, is_just_now, save_record
from stores import StoreUnderTest

from team_mind_mcp.storage import (
    InvalidTenantIdError,
    PluginRecord,
    Storage,
    TenantNotFoundError,
)

MY_PLUGIN = PluginRecord(
    name="my_plugin", plugin_type="tool_provider", module_path="my_module.MyPlugin"
)

CALLS: dict[str, Callable[[Storage], Awaitable[object]]] = {
    "list tenants": lambda storage: storage.list_tenants(),
    "add a tenant": lambda storage: storage.create_tenant("acme"),
    "get records": lambda storage: storage.records_of("default"),
    "list plugins": lambda storage: storage.enabled_plugins(),
    "save a plugin": lambda storage: storage.save_plugin(MY_PLUGIN),
    "look up a plugin": lambda storage: storage.has_plugin("notes"),
    "remove a plugin": lambda storage: storage.disable_plugin("notes"),
}


# --- Opening and closing ---


async def test_the_default_tenant_is_there_from_the_start(
    storage: Storage,
) -> None:
    """AC-2: open() creates the default tenant"""
    [tenant] = await storage.list_tenants()
    assert tenant.tenant_id == "default"


async def test_tenants_and_plugins_are_still_there_after_a_restart(
    store: StoreUnderTest, storage: Storage
) -> None:
    """
    AC-2: open() is safe to call on an existing store
    AC-7: Plugin records are kept with the tenants
    """
    # Given a storage with a tenant and a plugin record, which is closed
    await storage.create_tenant("acme")
    await storage.save_plugin(MY_PLUGIN)
    before = (await storage.list_tenants(), await storage.enabled_plugins())
    await storage.close()

    # When the store is opened again
    restarted = store.connect()
    await restarted.open()
    after = (await restarted.list_tenants(), await restarted.enabled_plugins())
    await restarted.close()

    # Then it has the same tenants and plugins
    assert after == before
    assert [len(part) for part in after] == [2, 1]


@pytest.mark.parametrize("use", CALLS.values(), ids=CALLS)
async def test_a_store_has_to_be_open(
    store: StoreUnderTest, use: Callable[[Storage], Awaitable[object]]
) -> None:
    """SPEC-010 / STORY-001 / AC-1, AC-8: It Works from open() to close()"""
    # Given a store that isn't open yet
    storage = store.connect()
    with pytest.raises(RuntimeError):
        await use(storage)

    # When it is opened, then it can be used
    await storage.open()
    await use(storage)

    # And when it is closed, then it can't be any more
    await storage.close()
    with pytest.raises(RuntimeError):
        await use(storage)


async def test_records_can_only_be_used_while_their_store_is_open(
    store: StoreUnderTest,
) -> None:
    # Given the records of a tenant
    storage = store.connect()
    await storage.open()
    records = await storage.records_of("default")

    # When their store is closed, then they can't be read or saved any more
    await storage.close()
    with pytest.raises(RuntimeError):
        await records.documents_at("note://1")
    with pytest.raises(RuntimeError):
        await save_record(records)


async def test_two_programs_see_the_same(
    store: StoreUnderTest, storage: Storage
) -> None:
    # Given another program that has the same store open
    other_program = store.connect()
    await other_program.open()

    # When it adds a tenant with a record
    await other_program.create_tenant("acme")
    await save_record(await other_program.records_of("acme"), "note://1")
    await other_program.close()

    # Then this one has both
    acme = await storage.records_of("acme")
    assert await find_uris(acme) == ["note://1"]


# --- Tenants ---


async def test_a_tenant_is_listed_with_its_metadata_and_age(
    storage: Storage,
) -> None:
    """
    AC-3: create_tenant adds a tenant, with its metadata
    AC-4: list_tenants
    """
    # Given a tenant with metadata, and one without
    await storage.create_tenant("acme", metadata={"region": "us-east"})
    await storage.create_tenant("bob")

    # When all are listed
    listed = await storage.list_tenants()

    # Then each has its own metadata, and says that it was created just now
    assert {tenant.tenant_id: tenant.metadata for tenant in listed} == {
        "default": None,
        "acme": {"region": "us-east"},
        "bob": None,
    }
    assert all(is_just_now(tenant.created_at) for tenant in listed)


async def test_creating_a_tenant_again_changes_nothing(storage: Storage) -> None:
    """AC-3: create_tenant is idempotent"""
    # Given a tenant
    await storage.create_tenant("acme", metadata={"region": "us-east"})
    before = await storage.list_tenants()

    # When it is created again with other metadata, then it stays as it was
    await storage.create_tenant("acme", metadata={"region": "eu-west"})
    assert await storage.list_tenants() == before


async def test_a_tenant_never_sees_the_records_of_another(
    storage: Storage,
) -> None:
    """STORY-008: search within a tenant is isolated"""
    # Given two tenants
    for name in ("alice", "bob"):
        await storage.create_tenant(name)
    alice, bob = await storage.records_of("alice"), await storage.records_of("bob")

    # When one of them saves a record
    record = await save_record(alice, "note://1")

    # Then only that one has it
    [found] = await alice.versions_at("note://1", "notes")
    assert found.id == record
    assert await find_uris(alice) == ["note://1"]
    assert await bob.versions_at("note://1", "notes") == []
    assert await find_uris(bob) == []


async def test_a_tenant_that_was_not_created_has_no_records(storage: Storage) -> None:
    """SPEC-010 / STORY-001 / AC-5: An Unregistered Tenant Is an Error"""
    with pytest.raises(TenantNotFoundError, match="acme"):
        await storage.records_of("acme")


# --- What a tenant may be called ---


@pytest.mark.parametrize(
    "tenant_id",
    [
        "",
        ".",
        "..",
        "../x",
        "a/b",
        "/x",
        "a\\b",
        "c:x",
        "ACME~1",
        "a.",
        "a ",
        " a",
        "a\n",
        "a\0",
        "a\u200eb",
        "\udcff",
        "CON",
        "CONIN$",
        "prn",
        "aux.txt",
        "nul .txt",
        "com1",
        "LPT³",
        "x" * 201,
        "é" * 101,
        None,
    ],
)
async def test_a_name_that_cannot_be_a_folder_everywhere_is_refused(
    storage: Storage, tenant_id: Any
) -> None:
    # When a tenant is created whose id some system can't use as a folder name
    with pytest.raises(InvalidTenantIdError):
        await storage.create_tenant(tenant_id)

    # Then it isn't added
    assert [tenant.tenant_id for tenant in await storage.list_tenants()] == ["default"]


@pytest.mark.parametrize(
    ("existing", "look_alike"),
    [
        ("Acme", "acme"),
        ("café", "CAFE\u0301"),
        ("Straße", "STRASSE"),
        ("ταΰγετος", "ταΰγετος".upper()),
        ("می\u200cروم", "میروم"),
    ],
)
async def test_names_that_some_disks_mix_up_are_refused(
    storage: Storage, existing: str, look_alike: str
) -> None:
    # Given a tenant
    await storage.create_tenant(existing)

    # When one is added that some disks would give the same folder
    with pytest.raises(InvalidTenantIdError, match="too close to the existing"):
        await storage.create_tenant(look_alike)

    # Then the existing one still works
    await storage.create_tenant(existing)
    await storage.records_of(existing)


# --- Plugins that were added ---


async def test_a_plugin_record_is_kept_whole(storage: Storage) -> None:
    """
    AC-002: Save Plugin Record
    AC-006: Event Filter Serialized as JSON
    """
    # Given a saved plugin record with a config and an event filter
    saved = PluginRecord(
        name="test_plugin",
        plugin_type="tool_provider",
        module_path="my_plugins.TestPlugin",
        config={"key": "value"},
        event_filter={"plugins": ["a"], "record_types": ["b"]},
    )
    await storage.save_plugin(saved)

    # When it is retrieved, then all of it comes back
    assert await storage.enabled_plugins() == [saved]


async def test_a_disabled_plugin_record_stays_but_is_not_listed(
    storage: Storage,
) -> None:
    """
    AC-003: Retrieve Enabled Plugins
    AC-004: Disable Plugin
    """
    # Given three plugin records
    for name in ("p1", "p2", "p3"):
        await storage.save_plugin(replace(MY_PLUGIN, name=name))

    # When one is disabled
    assert await storage.disable_plugin("p3") is True

    # Then only the others are listed, and its record still exists
    enabled = await storage.enabled_plugins()
    assert [record.name for record in enabled] == ["p1", "p2"]
    assert await storage.has_plugin("p3") is True


async def test_an_unknown_plugin_cannot_be_disabled(storage: Storage) -> None:
    """AC-7: Plugin registry methods"""
    # Given a plugin record
    await storage.save_plugin(MY_PLUGIN)

    # When another name is disabled, then the answer is no
    assert await storage.disable_plugin("nonexistent") is False

    # And the record is still there
    assert await storage.enabled_plugins() == [MY_PLUGIN]


async def test_a_plugin_that_is_saved_again_has_only_its_new_options(
    storage: Storage,
) -> None:
    # Given a plugin with options
    given = replace(MY_PLUGIN, config={"key": "value"}, semantic_types=["a"])
    await storage.save_plugin(given)

    # When it is saved again with others
    changed = replace(MY_PLUGIN, supported_media_types=["text/plain"])
    await storage.save_plugin(changed)

    # Then it has those, and there is one of it
    assert await storage.enabled_plugins() == [changed]


async def test_a_built_in_plugin_can_be_noted_as_removed(storage: Storage) -> None:
    # Given a plugin that nobody added or removed
    assert not await storage.has_plugin("my_plugin")

    # When it is noted as removed, then it has a record but isn't listed
    await storage.save_plugin(MY_PLUGIN, enabled=False)
    assert await storage.has_plugin("my_plugin")
    assert await storage.enabled_plugins() == []
