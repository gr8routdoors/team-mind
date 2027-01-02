"""The database that lists the tenants and the plugins that were added."""

import json
import sqlite3

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.storage.records import PluginRecord, Tenant
from team_mind_mcp.storage.sqlite import setup
from team_mind_mcp.storage.tenant_ids import InvalidTenantIdError, may_share_a_folder

_PLUGINS = """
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
"""

# The columns that the table didn't have at first.
_LATER_PLUGIN_COLUMNS = {
    "semantic_types": "JSON",
    "supported_media_types": "JSON",
}

_TENANTS = """
    CREATE TABLE IF NOT EXISTS tenants (
        tenant_id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        metadata JSON
    )
"""


def connect(path: str) -> sqlite3.Connection:
    """Open the database, create it if it doesn't exist, and bring it up to date."""
    connection = sqlite3.connect(path)
    try:
        _create_tables(connection)
    except Exception:
        connection.close()
        raise
    return connection


def _create_tables(connection: sqlite3.Connection) -> None:
    """Create the tables, or bring those of an older version up to date."""
    with connection:
        connection.execute(_PLUGINS)
        setup.add_columns(connection, "registered_plugins", _LATER_PLUGIN_COLUMNS)
        connection.execute(_TENANTS)


# --- Tenants ---


def has_tenant(connection: sqlite3.Connection, tenant_id: str) -> bool:
    """Whether there is a tenant with this id."""
    try:
        found = connection.execute(
            "SELECT 1 FROM tenants WHERE tenant_id = ?", (tenant_id,)
        )
    except UnicodeEncodeError:
        return False
    return found.fetchone() is not None


def add_tenant(
    connection: sqlite3.Connection, tenant_id: str, metadata: JsonObject | None
) -> None:
    """Add a tenant, unless another program has just added it.

    Raises:
        InvalidTenantIdError: Some disks would give it an existing tenant's folder.
    """
    with connection:
        # Locked first, so that no other program adds a look-alike meanwhile.
        connection.execute("BEGIN IMMEDIATE")
        _refuse_look_alike(connection, tenant_id)
        connection.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, metadata) VALUES (?, ?)",
            (tenant_id, _to_json(metadata)),
        )


def _refuse_look_alike(connection: sqlite3.Connection, tenant_id: str) -> None:
    others = connection.execute(
        "SELECT tenant_id FROM tenants WHERE tenant_id IS NOT NULL AND tenant_id != ?",
        (tenant_id,),
    )
    for (existing,) in others:
        if may_share_a_folder(tenant_id, existing):
            raise InvalidTenantIdError(
                f"Invalid tenant id {tenant_id!r}: it is too close to the "
                f"existing tenant {existing!r}."
            )


def list_tenants(connection: sqlite3.Connection) -> list[Tenant]:
    """All tenants, with what was noted about each."""
    rows = connection.execute("SELECT tenant_id, created_at, metadata FROM tenants")
    return [
        Tenant(
            tenant_id=tenant_id,
            created_at=created_at,
            metadata=json.loads(metadata) if metadata else None,
        )
        for tenant_id, created_at, metadata in rows
    ]


# --- Plugins that were added ---


def save_plugin(
    connection: sqlite3.Connection, plugin: PluginRecord, *, enabled: bool
) -> None:
    """Save a plugin's record, in place of the one with its name if there is one."""
    with connection:
        connection.execute(
            "INSERT OR REPLACE INTO registered_plugins "
            "(plugin_name, plugin_type, module_path, config, event_filter, "
            "semantic_types, supported_media_types, enabled) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plugin.name,
                plugin.plugin_type,
                plugin.module_path,
                _to_json(plugin.config or None),
                _to_json(plugin.event_filter),
                _to_json(plugin.semantic_types),
                _to_json(plugin.supported_media_types),
                enabled,
            ),
        )


def enabled_plugins(connection: sqlite3.Connection) -> list[PluginRecord]:
    """The records of the plugins that weren't removed."""
    rows = connection.execute(
        "SELECT plugin_name, plugin_type, module_path, config, event_filter, "
        "semantic_types, supported_media_types "
        "FROM registered_plugins WHERE enabled = 1"
    )
    return [
        PluginRecord(
            name=name,
            plugin_type=plugin_type,
            module_path=module_path,
            config=json.loads(config or "null"),
            event_filter=json.loads(event_filter or "null"),
            semantic_types=json.loads(semantic_types or "null"),
            # An empty list was accepted before it had an effect.
            supported_media_types=json.loads(media_types or "null") or None,
        )
        for (
            name,
            plugin_type,
            module_path,
            config,
            event_filter,
            semantic_types,
            media_types,
        ) in rows
    ]


def has_plugin(connection: sqlite3.Connection, name: str) -> bool:
    """Whether there is a record of a plugin, enabled or not."""
    found = connection.execute(
        "SELECT 1 FROM registered_plugins WHERE plugin_name = ?", (name,)
    )
    return found.fetchone() is not None


def disable_plugin(connection: sqlite3.Connection, name: str) -> bool:
    """Note that a plugin was removed, and return whether it has a record."""
    with connection:
        changed = connection.execute(
            "UPDATE registered_plugins SET enabled = 0 WHERE plugin_name = ?", (name,)
        )
        return changed.rowcount > 0


def _to_json(value: JsonObject | list[str] | None) -> str | None:
    """A value as it is stored. None is left out."""
    return None if value is None else json.dumps(value)
