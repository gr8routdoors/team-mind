"""The storage of every tenant, and the list of tenants and added plugins."""

import json
import logging
import os
import sqlite3
from collections import Counter, OrderedDict
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, TypedDict

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_ids import (
    InvalidTenantIdError,
    check_new_tenant_id,
    may_share_a_folder,
    tenant_folder,
)

logger = logging.getLogger(__name__)

_MAX_OPEN_ADAPTERS = 64


class Tenant(TypedDict):
    """A registered tenant."""

    tenant_id: str
    created_at: str
    metadata: JsonObject | None


class PluginRecord(TypedDict):
    """A plugin that was added while the server ran, with the options it was given."""

    plugin_name: str
    plugin_type: str
    module_path: str
    config: JsonObject | None
    event_filter: JsonObject | None
    semantic_types: list[str] | None
    supported_media_types: list[str] | None


class TenantStorageManager:
    """Manages per-tenant SQLite databases and the global system.sqlite."""

    def __init__(self, base_path: str):
        self.base_path = base_path
        self._adapters: OrderedDict[str, StorageAdapter] = OrderedDict()
        self._in_use: Counter[str] = Counter()
        self._system_conn: sqlite3.Connection | None = None

    @property
    def _system_connection(self) -> sqlite3.Connection:
        """The open system.sqlite.

        Raises:
            RuntimeError: It isn't open.
        """
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        return self._system_conn

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def initialize(self) -> None:
        """Initialize system.sqlite and ensure default tenant exists."""
        os.makedirs(self.base_path, exist_ok=True)
        system_db_path = os.path.join(self.base_path, "system.sqlite")
        self._system_conn = sqlite3.connect(system_db_path)

        with self._system_conn:
            self._system_conn.execute("""
                CREATE TABLE IF NOT EXISTS registered_plugins (
                    plugin_name TEXT PRIMARY KEY,
                    plugin_type TEXT NOT NULL,
                    module_path TEXT NOT NULL,
                    config JSON,
                    event_filter JSON,
                    semantic_types JSON,
                    supported_media_types JSON,
                    enabled INTEGER DEFAULT 1,
                    registered_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            # Migrate existing registered_plugins: add columns if missing
            cursor = self._system_conn.execute("PRAGMA table_info(registered_plugins)")
            plugin_columns = {row[1] for row in cursor.fetchall()}
            if "semantic_types" not in plugin_columns:
                self._system_conn.execute(
                    "ALTER TABLE registered_plugins ADD COLUMN semantic_types JSON"
                )
            if "supported_media_types" not in plugin_columns:
                self._system_conn.execute(
                    "ALTER TABLE registered_plugins ADD COLUMN "
                    "supported_media_types JSON"
                )
            self._system_conn.execute("""
                CREATE TABLE IF NOT EXISTS tenants (
                    tenant_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    metadata JSON
                )
            """)

        # Auto-create the default tenant
        self.create_tenant("default")

    def close(self) -> None:
        """Close all open tenant adapters and the system connection."""
        for adapter in self._adapters.values():
            adapter.close()
        self._adapters.clear()

        if self._system_conn is not None:
            self._system_conn.close()
            self._system_conn = None

    # ------------------------------------------------------------------
    # Tenant management
    # ------------------------------------------------------------------

    def create_tenant(self, tenant_id: str, metadata: JsonObject | None = None) -> None:
        """Register a new tenant in system.sqlite.

        Idempotent: calling with an already-registered tenant_id does nothing.
        Does NOT create the directory or data.sqlite (lazy).

        Raises InvalidTenantIdError if the id can't name a folder on every
        system, or if some disks would give it an existing tenant's folder.
        """
        conn = self._system_connection
        if self._is_registered(tenant_id):
            return
        check_new_tenant_id(tenant_id)

        with conn:
            # Locked first, so that no other process adds a look-alike meanwhile.
            conn.execute("BEGIN IMMEDIATE")
            self._refuse_look_alike(tenant_id)
            conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, metadata) VALUES (?, ?)",
                (tenant_id, json.dumps(metadata) if metadata is not None else None),
            )

    def _is_registered(self, tenant_id: str) -> bool:
        try:
            row = self._system_connection.execute(
                "SELECT 1 FROM tenants WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()
        except UnicodeEncodeError:
            return False
        return row is not None

    def _refuse_look_alike(self, tenant_id: str) -> None:
        others = self._system_connection.execute(
            "SELECT tenant_id FROM tenants WHERE tenant_id IS NOT NULL "
            "AND tenant_id != ?",
            (tenant_id,),
        )
        for (existing,) in others:
            if may_share_a_folder(tenant_id, existing):
                raise InvalidTenantIdError(
                    f"Invalid tenant id {tenant_id!r}: it is too close to the "
                    f"existing tenant {existing!r}."
                )

    def list_tenants(self) -> list[Tenant]:
        """Return all registered tenants from system.sqlite."""
        cursor = self._system_connection.execute(
            "SELECT tenant_id, created_at, metadata FROM tenants"
        )
        return [
            {
                "tenant_id": tenant_id,
                "created_at": created_at,
                "metadata": json.loads(metadata) if metadata else None,
            }
            for tenant_id, created_at, metadata in cursor
        ]

    def get_adapter(self, tenant_id: str) -> StorageAdapter:
        """Get or lazily create a StorageAdapter for a tenant.

        Raises ValueError if the tenant is not registered in system.sqlite, or
        if its id doesn't name a folder of its own. When 64 adapters are open, the
        least recently used one is closed, but never one that ``keep_open`` lent.
        """
        if not self._is_registered(tenant_id):
            raise ValueError(f"Tenant '{tenant_id}' is not registered")

        # Return cached adapter (move to end to mark as recently used)
        if tenant_id in self._adapters:
            self._adapters.move_to_end(tenant_id)
            return self._adapters[tenant_id]

        adapter = self._open(tenant_id)

        self._make_room()
        self._adapters[tenant_id] = adapter
        return adapter

    def _make_room(self) -> None:
        """Close the least recently used adapters that nobody is using."""
        for tenant_id in list(self._adapters):
            if len(self._adapters) < _MAX_OPEN_ADAPTERS:
                break
            if not self._in_use[tenant_id]:
                self._adapters.pop(tenant_id).close()

    def _open(self, tenant_id: str) -> StorageAdapter:
        """Open a tenant's database, and create it if it doesn't exist yet."""
        tenant_dir = tenant_folder(os.path.join(self.base_path, "tenants"), tenant_id)
        os.makedirs(tenant_dir, exist_ok=True)
        adapter = StorageAdapter(os.path.join(tenant_dir, "data.sqlite"))
        try:
            adapter.initialize()
        except Exception:
            adapter.close()
            raise
        return adapter

    @contextmanager
    def keep_open(self, tenant_id: str) -> Generator[StorageAdapter]:
        """Lend a tenant's adapter, and don't evict it until the caller is done.

        Work that waits in between, such as an ingestion, needs this: other work
        can open enough tenants in the meantime to close an adapter in use.
        """
        self._in_use[tenant_id] += 1
        try:
            yield self.get_adapter(tenant_id)
        finally:
            self._in_use[tenant_id] -= 1

    # ------------------------------------------------------------------
    # Plugin registry (delegates to system.sqlite)
    # ------------------------------------------------------------------

    def save_plugin_record(
        self,
        plugin_name: str,
        plugin_type: str,
        module_path: str,
        config: JsonObject | None = None,
        event_filter_json: JsonObject | None = None,
        semantic_types: list[str] | None = None,
        supported_media_types: list[str] | None = None,
        *,
        enabled: bool = True,
    ) -> None:
        """Persist a dynamically registered plugin to system.sqlite."""
        conn = self._system_connection
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO registered_plugins "
                "(plugin_name, plugin_type, module_path, config, event_filter, "
                "semantic_types, supported_media_types, enabled) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    plugin_name,
                    plugin_type,
                    module_path,
                    json.dumps(config) if config else None,
                    json.dumps(event_filter_json)
                    if event_filter_json is not None
                    else None,
                    json.dumps(semantic_types) if semantic_types is not None else None,
                    json.dumps(supported_media_types)
                    if supported_media_types is not None
                    else None,
                    enabled,
                ),
            )

    def get_enabled_plugin_records(self) -> list[PluginRecord]:
        """Retrieve all enabled plugin records from system.sqlite."""
        cursor = self._system_connection.execute(
            "SELECT plugin_name, plugin_type, module_path, config, event_filter, "
            "semantic_types, supported_media_types "
            "FROM registered_plugins WHERE enabled = 1"
        )
        return [
            {
                "plugin_name": row[0],
                "plugin_type": row[1],
                "module_path": row[2],
                "config": json.loads(row[3]) if row[3] else None,
                "event_filter": json.loads(row[4]) if row[4] else None,
                "semantic_types": json.loads(row[5]) if row[5] else None,
                # An empty list was accepted before it had an effect.
                "supported_media_types": json.loads(row[6] or "null") or None,
            }
            for row in cursor.fetchall()
        ]

    def has_plugin_record(self, plugin_name: str) -> bool:
        """Whether a plugin was added or removed while the server ran."""
        cursor = self._system_connection.execute(
            "SELECT 1 FROM registered_plugins WHERE plugin_name = ?", (plugin_name,)
        )
        return cursor.fetchone() is not None

    def disable_plugin_record(self, plugin_name: str) -> bool:
        """Mark a plugin as disabled in system.sqlite. Returns True if found."""
        conn = self._system_connection
        with conn:
            cursor = conn.execute(
                "UPDATE registered_plugins SET enabled = 0 WHERE plugin_name = ?",
                (plugin_name,),
            )
            return cursor.rowcount > 0

    def delete_plugin_record(self, plugin_name: str) -> bool:
        """Remove a plugin record from system.sqlite. Returns True if found."""
        conn = self._system_connection
        with conn:
            cursor = conn.execute(
                "DELETE FROM registered_plugins WHERE plugin_name = ?",
                (plugin_name,),
            )
            return cursor.rowcount > 0

    def query_across_tenants(
        self,
        query_fn: Callable[[StorageAdapter], Sequence[Mapping[str, Any]]],
        *,
        sort_key: str = "final_rank",
        sort_descending: bool = False,
        tenant_ids: list[str] | None = None,
        limit: int | None = None,
    ) -> list[JsonObject]:
        """Run a query on several tenants and merge what it finds.

        Args:
            query_fn: Runs the query on one tenant's storage.
            sort_key: The field that ranks the results. Those without it come last.
            sort_descending: Whether a higher value is better, as for
                ``weight_rank``. For ``final_rank`` a lower one is.
            tenant_ids: The tenants to query, or None for all of them. One that
                doesn't exist holds nothing.
            limit: How many of the merged results to return, or None for all.

        Returns:
            The results, best first, each with the ``tenant_id`` it came from.

        Raises:
            ValueError: The query itself is wrong.
            Exception: Whatever went wrong with a tenant, if nothing was found. A
                tenant that fails is left out, with a warning, if another one has
                results.
        """
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        if limit is not None and limit < 0:
            raise ValueError("limit can't be negative")
        if tenant_ids is None:
            tenant_ids = [tenant["tenant_id"] for tenant in self.list_tenants()]

        merged: list[JsonObject] = []
        failures: list[Exception] = []
        for tenant_id in dict.fromkeys(tenant_ids):
            if not self._is_registered(tenant_id):
                logger.warning("There is no tenant %r to query", tenant_id)
                continue
            try:
                rows = query_fn(self.get_adapter(tenant_id))
            except Exception as error:
                logger.warning("Tenant %r could not be queried: %s", tenant_id, error)
                failures.append(error)
                continue
            merged.extend({**row, "tenant_id": tenant_id} for row in rows)
        if failures and not merged:
            raise failures[0]

        worst = float("-inf") if sort_descending else float("inf")
        merged.sort(key=lambda row: row.get(sort_key, worst), reverse=sort_descending)
        return merged[:limit]
