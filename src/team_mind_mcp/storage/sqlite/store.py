"""The store that keeps each tenant's records in a SQLite file of its own."""

import os
import sqlite3
from collections import OrderedDict
from collections.abc import Generator
from contextlib import contextmanager
from functools import partial

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.storage.errors import TenantNotFoundError
from team_mind_mcp.storage.interface import Storage
from team_mind_mcp.storage.records import PluginRecord, Tenant
from team_mind_mcp.storage.sqlite import system
from team_mind_mcp.storage.sqlite.data_file import DataFile
from team_mind_mcp.storage.sqlite.failures import as_storage_errors
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.tenant_ids import InvalidTenantIdError, check_new_tenant_id

_MOST_OPEN_FILES = 64


class SqliteStorage(Storage):
    """A folder with the tenants' files, and one that lists tenants and plugins."""

    def __init__(self, folder: str) -> None:
        self.folder = folder
        self._system: sqlite3.Connection | None = None
        # By tenant, with the one that was used longest ago first.
        self._open_files: OrderedDict[str, DataFile] = OrderedDict()

    async def open(self) -> None:
        os.makedirs(self.folder, exist_ok=True)
        with as_storage_errors():
            self._system = system.connect(os.path.join(self.folder, "system.sqlite"))
        await self.create_tenant("default")

    async def close(self) -> None:
        for file in self._open_files.values():
            file.close()
        self._open_files.clear()
        if self._system is not None:
            self._system.close()
            self._system = None

    @contextmanager
    def _system_file(self) -> Generator[sqlite3.Connection]:
        """Use the connection to the file that lists tenants and plugins.

        Raises:
            RuntimeError: The storage isn't open.
            StorageError: SQLite failed.
        """
        if self._system is None:
            raise RuntimeError("The storage is not open")
        with as_storage_errors():
            yield self._system

    # --- Tenants ---

    async def create_tenant(
        self, tenant_id: str, metadata: JsonObject | None = None
    ) -> None:
        with self._system_file() as connection:
            if not system.has_tenant(connection, tenant_id):
                check_new_tenant_id(tenant_id)
                system.add_tenant(connection, tenant_id, metadata)

    async def list_tenants(self) -> list[Tenant]:
        with self._system_file() as connection:
            return system.list_tenants(connection)

    async def records_of(self, tenant_id: str) -> SqliteRecordStore:
        with self._system_file() as connection:
            is_known = system.has_tenant(connection, tenant_id)
        if not is_known:
            raise TenantNotFoundError(f"Tenant '{tenant_id}' is not registered")
        # Opened at once, so that a file that can't be opened is noticed here.
        file = self._file_of(tenant_id)
        return SqliteRecordStore(file.path, partial(self._file_of, tenant_id))

    def _file_of(self, tenant_id: str) -> DataFile:
        """The file of a tenant, which is opened if it isn't open yet.

        It is only sure to stay open until the next ``await``, because the files that
        were used longest ago are closed to make room for others.

        Raises:
            InvalidTenantIdError: The id names no folder.
            RuntimeError: The storage isn't open.
        """
        file = self._open_files.get(tenant_id) or self._open_file(tenant_id)
        self._open_files[tenant_id] = file
        self._open_files.move_to_end(tenant_id)
        while len(self._open_files) > _MOST_OPEN_FILES:
            _, unused = self._open_files.popitem(last=False)
            unused.close()
        return file

    def _open_file(self, tenant_id: str) -> DataFile:
        """Open a tenant's file, and create it if it doesn't exist yet."""
        if self._system is None:
            raise RuntimeError("The storage is not open")
        folder = _folder_of(tenant_id, os.path.join(self.folder, "tenants"))
        os.makedirs(folder, exist_ok=True)
        file = DataFile(os.path.join(folder, "data.sqlite"))
        file.open()
        return file

    # --- Plugins that were added ---

    async def save_plugin(self, plugin: PluginRecord, *, enabled: bool = True) -> None:
        with self._system_file() as connection:
            system.save_plugin(connection, plugin, enabled=enabled)

    async def enabled_plugins(self) -> list[PluginRecord]:
        with self._system_file() as connection:
            return system.enabled_plugins(connection)

    async def has_plugin(self, name: str) -> bool:
        with self._system_file() as connection:
            return system.has_plugin(connection, name)

    async def disable_plugin(self, name: str) -> bool:
        with self._system_file() as connection:
            return system.disable_plugin(connection, name)


def _folder_of(tenant_id: str, tenants_folder: str) -> str:
    """The folder of a tenant.

    Tenants from before the rules for new ids are still served, as long as the id
    names a folder directly inside ``tenants_folder`` on this system.

    Raises:
        InvalidTenantIdError: The id leads anywhere else.
    """
    tenants_folder = os.path.abspath(tenants_folder)
    folder = os.path.abspath(os.path.join(tenants_folder, tenant_id))
    if os.path.split(folder) != (tenants_folder, tenant_id):
        raise InvalidTenantIdError(
            f"Invalid tenant id {tenant_id[:50]!r}: it doesn't name a folder."
        )
    return folder
