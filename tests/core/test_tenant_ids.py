"""A tenant's id is also the name of its data folder."""

import multiprocessing
import sqlite3
from contextlib import closing, suppress
from multiprocessing.synchronize import Barrier
from pathlib import Path
from typing import Any

import pytest

from team_mind_mcp.search import ask_tenants
from team_mind_mcp.storage import RecordStore
from team_mind_mcp.tenant_ids import InvalidTenantIdError
from team_mind_mcp.tenant_manager import TenantStorageManager


def data_file(tenants: TenantStorageManager, tenant_id: str) -> Path:
    """Where the data of a tenant belongs."""
    return Path(tenants.base_path, "tenants", tenant_id, "data.sqlite")


def register_without_checks(
    tenants: TenantStorageManager, tenant_id: str | None
) -> None:
    """Add a tenant to the registry without the checks that a new one gets."""
    database = Path(tenants.base_path, "system.sqlite")
    with closing(sqlite3.connect(database)) as registry, registry:
        registry.execute("INSERT INTO tenants (tenant_id) VALUES (?)", (tenant_id,))


@pytest.mark.parametrize(
    "tenant_id",
    [
        "user-123",
        "ann@example.com",
        "O'Brien & Sons, Ltd (EU)",
        "+15551234567",
        "-1001",
        ".team#1",
        "café",
        "cafe\u0301",
        "हिन्दी",
        "می\u200cروم",
        "山田\u3000太郎",
        "console",
        "com",
        "x" * 200,
    ],
)
def test_ordinary_names_get_their_own_folder(
    tenants: TenantStorageManager, tenant_id: str
) -> None:
    # When a tenant with an ordinary name is created and opened
    tenants.create_tenant(tenant_id)
    tenants.get_adapter(tenant_id)

    # Then its data is kept in a folder of that name
    assert data_file(tenants, tenant_id).is_file()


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
def test_a_name_that_cannot_be_a_folder_everywhere_is_refused(
    tenants: TenantStorageManager, tenant_id: Any
) -> None:
    # When a tenant is created whose id some system can't use as a folder name
    with pytest.raises(InvalidTenantIdError):
        tenants.create_tenant(tenant_id)

    # Then it isn't added
    assert [tenant["tenant_id"] for tenant in tenants.list_tenants()] == ["default"]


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
def test_names_that_some_disks_mix_up_are_refused(
    tenants: TenantStorageManager, existing: str, look_alike: str
) -> None:
    # Given a tenant
    tenants.create_tenant(existing)

    # When one is added that some disks would give the same folder
    with pytest.raises(InvalidTenantIdError, match="too close to the existing"):
        tenants.create_tenant(look_alike)

    # Then the existing one still works
    tenants.create_tenant(existing)
    tenants.get_adapter(existing)


def test_a_relative_data_folder_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a data folder named relative to the current one
    monkeypatch.chdir(tmp_path)
    manager = TenantStorageManager("data")
    manager.initialize()

    # When a tenant is created and opened
    manager.create_tenant("acme")
    manager.get_adapter("acme")
    manager.close()

    # Then its data is kept there
    assert (tmp_path / "data" / "tenants" / "acme" / "data.sqlite").is_file()


def try_to_create(base_path: str, tenant_id: str, start: Barrier) -> None:
    """Add a tenant to a data folder, at the moment that all others do too."""
    manager = TenantStorageManager(base_path)
    manager.initialize()
    start.wait()
    with suppress(InvalidTenantIdError):
        manager.create_tenant(tenant_id)
    manager.close()


def test_look_alikes_added_at_the_same_moment_do_not_both_get_in(
    tenants: TenantStorageManager,
) -> None:
    # Given four processes that share the data folder
    names = ["acme", "Acme", "ACME", "aCme"]
    context = multiprocessing.get_context("spawn")
    start = context.Barrier(len(names))
    processes = [
        context.Process(target=try_to_create, args=(tenants.base_path, name, start))
        for name in names
    ]

    # When each adds its own spelling of one name at the same moment
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=60)
    assert [process.exitcode for process in processes] == [0] * len(names)

    # Then only one of them is added
    [default, added] = [tenant["tenant_id"] for tenant in tenants.list_tenants()]
    assert default == "default"
    assert added in names


@pytest.mark.parametrize("tenant_id", ["org:team", "a.", "CON"])
def test_a_tenant_from_before_the_rules_still_opens(
    tenants: TenantStorageManager, tenant_id: str
) -> None:
    # Given a registered tenant whose id would be refused today
    register_without_checks(tenants, tenant_id)

    # When it is created again and opened
    tenants.create_tenant(tenant_id)
    tenants.get_adapter(tenant_id)

    # Then it has its own folder
    assert data_file(tenants, tenant_id).is_file()


@pytest.mark.parametrize("tenant_id", ["", ".", "..", "../x", "a/b", "a/../b", "/x"])
def test_a_registered_id_that_names_no_folder_is_not_opened(
    tenants: TenantStorageManager, tenant_id: str
) -> None:
    # Given a registry that lists an id that doesn't name a folder
    register_without_checks(tenants, tenant_id)

    # When it is opened, then it is refused
    with pytest.raises(InvalidTenantIdError):
        tenants.get_adapter(tenant_id)


async def test_a_registry_row_without_an_id_does_no_harm(
    tenants: TenantStorageManager,
) -> None:
    # Given a registry row that has no id
    register_without_checks(tenants, None)

    # When a tenant is added and all are queried
    tenants.create_tenant("acme")

    async def find_something(_: RecordStore) -> list[str]:
        return ["something"]

    found = await ask_tenants(tenants, find_something)

    # Then the row is passed over
    assert sorted(found) == [("acme", "something"), ("default", "something")]
