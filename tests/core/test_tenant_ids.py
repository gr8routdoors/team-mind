"""A tenant's id is also the name of its data folder."""

import multiprocessing

import pytest

from team_mind_mcp.tenant_ids import InvalidTenantIdError
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
def manager(tmp_path):
    manager = TenantStorageManager(str(tmp_path))
    manager.initialize()
    yield manager
    manager.close()


def _register_without_checks(manager, tenant_id):
    """Add a tenant the way versions before the rules did."""
    with manager._system_conn:
        manager._system_conn.execute(
            "INSERT INTO tenants (tenant_id) VALUES (?)", (tenant_id,)
        )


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
        "می\u200cخواهم",
        "山田\u3000太郎",
        "console",
        "com",
        "x" * 200,
    ],
)
def test_ordinary_names_get_their_own_folder(manager, tmp_path, tenant_id):
    # When a tenant with an ordinary name is created and opened
    manager.create_tenant(tenant_id)
    manager.get_adapter(tenant_id)

    # Then its data is kept in a folder of that name
    assert (tmp_path / "tenants" / tenant_id / "data.sqlite").is_file()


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
def test_a_name_that_cannot_be_a_folder_everywhere_is_refused(manager, tenant_id):
    # When a tenant is created whose id some system can't use as a folder name
    with pytest.raises(InvalidTenantIdError):
        manager.create_tenant(tenant_id)

    # Then it isn't added
    assert [t["tenant_id"] for t in manager.list_tenants()] == ["default"]


@pytest.mark.parametrize(
    ("existing", "look_alike"),
    [
        ("Acme", "acme"),
        ("café", "CAFE\u0301"),
        ("Straße", "STRASSE"),
        ("ταΰγετος", "ταΰγετος".upper()),
        ("می\u200cخواهم", "میخواهم"),
    ],
)
def test_names_that_some_disks_mix_up_are_refused(manager, existing, look_alike):
    # Given a tenant
    manager.create_tenant(existing)

    # When one is added that some disks would give the same folder
    with pytest.raises(InvalidTenantIdError, match="too close to the existing"):
        manager.create_tenant(look_alike)

    # Then the existing one still works
    manager.create_tenant(existing)
    manager.get_adapter(existing)


def test_a_relative_data_folder_works(tmp_path, monkeypatch):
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


def _try_to_create(base_path, tenant_id, start):
    manager = TenantStorageManager(base_path)
    manager.initialize()
    start.wait()
    try:
        manager.create_tenant(tenant_id)
    except InvalidTenantIdError:
        pass
    manager.close()


def test_look_alikes_added_at_the_same_moment_do_not_both_get_in(manager, tmp_path):
    # Given four processes that share the data folder
    names = ["acme", "Acme", "ACME", "aCme"]
    context = multiprocessing.get_context("spawn")
    start = context.Barrier(len(names))
    processes = [
        context.Process(target=_try_to_create, args=(str(tmp_path), name, start))
        for name in names
    ]

    # When each adds its own spelling of one name at the same moment
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=60)

    assert [process.exitcode for process in processes] == [0] * len(names)

    # Then only one of them is added
    added = [t["tenant_id"] for t in manager.list_tenants()]
    assert len(added) == 2


@pytest.mark.parametrize("tenant_id", ["org:team", "a.", "CON"])
def test_a_tenant_from_before_the_rules_still_opens(manager, tmp_path, tenant_id):
    # Given a registered tenant whose id would be refused today
    _register_without_checks(manager, tenant_id)

    # When it is created again and opened
    manager.create_tenant(tenant_id)
    manager.get_adapter(tenant_id)

    # Then it has its own folder
    assert (tmp_path / "tenants" / tenant_id / "data.sqlite").is_file()


@pytest.mark.parametrize("tenant_id", ["", ".", "..", "../x", "a/b", "a/../b", "/x"])
def test_a_registered_id_that_names_no_folder_is_not_opened(manager, tenant_id):
    # Given a registry that lists an id that doesn't name a folder
    _register_without_checks(manager, tenant_id)

    # When it is opened, then it is refused
    with pytest.raises(InvalidTenantIdError):
        manager.get_adapter(tenant_id)


def test_a_registry_row_without_an_id_does_no_harm(manager):
    # Given a registry row that has no id
    _register_without_checks(manager, None)

    # When a tenant is added and all are queried
    manager.create_tenant("acme")
    found = manager.query_across_tenants(lambda _: [{"final_rank": 1}])

    # Then the row is passed over
    assert {row["tenant_id"] for row in found} == {"default", "acme"}
