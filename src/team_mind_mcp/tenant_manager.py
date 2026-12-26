import logging
import sqlite3
import json
import os
from collections import OrderedDict
from typing import Callable

from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_ids import (
    InvalidTenantIdError,
    check_new_tenant_id,
    may_share_a_folder,
    tenant_folder,
)

logger = logging.getLogger(__name__)

_MAX_OPEN_ADAPTERS = 64


class TenantStorageManager:
    """Manages per-tenant SQLite databases and the global system.sqlite."""

    def __init__(self, base_path: str):
        self.base_path = base_path
        self._adapters: OrderedDict[str, StorageAdapter] = OrderedDict()
        self._system_conn: sqlite3.Connection | None = None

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
                    "ALTER TABLE registered_plugins ADD COLUMN supported_media_types JSON"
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

    def create_tenant(self, tenant_id: str, metadata: dict | None = None) -> None:
        """Register a new tenant in system.sqlite.

        Idempotent: calling with an already-registered tenant_id does nothing.
        Does NOT create the directory or data.sqlite (lazy).

        Raises InvalidTenantIdError if the id can't name a folder on every
        system, or if some disks would give it an existing tenant's folder.
        """
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        if self._is_registered(tenant_id):
            return
        check_new_tenant_id(tenant_id)

        with self._system_conn:
            # Locked first, so that no other process adds a look-alike meanwhile.
            self._system_conn.execute("BEGIN IMMEDIATE")
            self._refuse_look_alike(tenant_id)
            self._system_conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, metadata) VALUES (?, ?)",
                (tenant_id, json.dumps(metadata) if metadata is not None else None),
            )

    def _is_registered(self, tenant_id: str) -> bool:
        try:
            row = self._system_conn.execute(
                "SELECT 1 FROM tenants WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()
        except UnicodeEncodeError:
            return False
        return row is not None

    def _refuse_look_alike(self, tenant_id: str) -> None:
        others = self._system_conn.execute(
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

    def list_tenants(self) -> list[dict]:
        """Return all registered tenants from system.sqlite."""
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        cursor = self._system_conn.execute(
            "SELECT tenant_id, created_at, metadata FROM tenants"
        )
        results = []
        for row in cursor.fetchall():
            results.append({
                "tenant_id": row[0],
                "created_at": row[1],
                "metadata": json.loads(row[2]) if row[2] else None,
            })
        return results

    def get_adapter(self, tenant_id: str) -> StorageAdapter:
        """Get or lazily create a StorageAdapter for a tenant.

        Raises ValueError if the tenant is not registered in system.sqlite, or
        if its id doesn't name a folder of its own. Applies LRU eviction when more
        than 64 adapters are open.
        """
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")

        if not self._is_registered(tenant_id):
            raise ValueError(f"Tenant '{tenant_id}' is not registered")

        # Return cached adapter (move to end to mark as recently used)
        if tenant_id in self._adapters:
            self._adapters.move_to_end(tenant_id)
            return self._adapters[tenant_id]

        tenant_dir = tenant_folder(os.path.join(self.base_path, "tenants"), tenant_id)

        # Evict least-recently-used adapter if at capacity
        if len(self._adapters) >= _MAX_OPEN_ADAPTERS:
            _, evicted = self._adapters.popitem(last=False)
            evicted.close()

        # Lazily create tenant directory and open adapter
        os.makedirs(tenant_dir, exist_ok=True)
        db_path = os.path.join(tenant_dir, "data.sqlite")

        adapter = StorageAdapter(db_path)
        try:
            adapter.initialize()
        except Exception:
            adapter.close()
            raise

        self._adapters[tenant_id] = adapter
        return adapter

    # ------------------------------------------------------------------
    # Plugin registry (delegates to system.sqlite)
    # ------------------------------------------------------------------

    def save_plugin_record(
        self,
        plugin_name: str,
        plugin_type: str,
        module_path: str,
        config: dict | None = None,
        event_filter_json: dict | None = None,
        semantic_types: list[str] | None = None,
        supported_media_types: list[str] | None = None,
    ) -> None:
        """Persist a dynamically registered plugin to system.sqlite."""
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        with self._system_conn:
            self._system_conn.execute(
                "INSERT OR REPLACE INTO registered_plugins "
                "(plugin_name, plugin_type, module_path, config, event_filter, "
                "semantic_types, supported_media_types) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    plugin_name,
                    plugin_type,
                    module_path,
                    json.dumps(config) if config else None,
                    json.dumps(event_filter_json) if event_filter_json else None,
                    json.dumps(semantic_types) if semantic_types is not None else None,
                    json.dumps(supported_media_types)
                    if supported_media_types is not None
                    else None,
                ),
            )

    def get_enabled_plugin_records(self) -> list[dict]:
        """Retrieve all enabled plugin records from system.sqlite."""
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        cursor = self._system_conn.execute(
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
                "supported_media_types": json.loads(row[6]) if row[6] else None,
            }
            for row in cursor.fetchall()
        ]

    def disable_plugin_record(self, plugin_name: str) -> bool:
        """Mark a plugin as disabled in system.sqlite. Returns True if found."""
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        with self._system_conn:
            cursor = self._system_conn.execute(
                "UPDATE registered_plugins SET enabled = 0 WHERE plugin_name = ?",
                (plugin_name,),
            )
            return cursor.rowcount > 0

    def delete_plugin_record(self, plugin_name: str) -> bool:
        """Remove a plugin record from system.sqlite. Returns True if found."""
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")
        with self._system_conn:
            cursor = self._system_conn.execute(
                "DELETE FROM registered_plugins WHERE plugin_name = ?",
                (plugin_name,),
            )
            return cursor.rowcount > 0

    def query_across_tenants(
        self,
        query_fn: Callable[[StorageAdapter], list[dict]],
        sort_key: str = "final_rank",
        sort_descending: bool = False,
        tenant_ids: list[str] | None = None,
    ) -> list[dict]:
        """Run query_fn on each tenant's adapter, inject tenant_id, merge and sort results.

        sort_descending=False: ascending (lower value = better, e.g. final_rank from KNN).
        sort_descending=True: descending (higher value = better, e.g. weight_rank).
        Results missing sort_key sort to the end regardless of direction.
        Tenants that fail get_adapter are skipped with a warning.
        """
        if self._system_conn is None:
            raise RuntimeError("TenantStorageManager not initialized")

        if tenant_ids is None:
            tenant_ids = [t["tenant_id"] for t in self.list_tenants()]

        merged: list[dict] = []
        for tenant_id in tenant_ids:
            try:
                adapter = self.get_adapter(tenant_id)
            except ValueError as error:
                logger.warning("query_across_tenants: skipping a tenant. %s", error)
                continue
            try:
                rows = query_fn(adapter)
            except Exception:
                logger.warning("query_across_tenants: query_fn failed for tenant %r", tenant_id)
                continue
            for row in rows:
                result = dict(row)
                result["tenant_id"] = tenant_id
                merged.append(result)

        _sentinel = float("inf") if not sort_descending else float("-inf")
        merged.sort(
            key=lambda r: r.get(sort_key, _sentinel),
            reverse=sort_descending,
        )
        return merged
