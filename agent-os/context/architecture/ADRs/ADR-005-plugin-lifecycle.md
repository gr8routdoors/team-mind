# ADR-005: Dynamic Plugin Lifecycle with Persistent State and Filtered Event Subscriptions

**Status:** Accepted
**Date:** 2026-03-26
**Spec:** SPEC-006 (Plugin Lifecycle Management)
**See also:** [ADR-002: Plugin Architecture](ADR-002-plugin-architecture.md), [Plugin Developer Guide](../plugin-developer-guide.md)

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../../../specs/SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Context

Team Mind's plugin system currently requires all plugins to be hardcoded in `cli.py` and registered at startup. There is no way to add, remove, or reconfigure plugins without restarting the server. Observers receive every ingestion event regardless of relevance. Nothing about the plugin roster or subscription preferences survives a restart.

This creates three limitations:

1. **No runtime extensibility.** Adding a new plugin requires code changes and a server restart. This defeats the purpose of a plugin architecture — it's effectively a module architecture.
2. **Fire hose only.** Every `IngestObserver` receives every `IngestionEvent`. At enterprise scale with many plugins and frequent ingestion, observers waste cycles filtering events they don't care about.
3. **No state persistence.** A power cycle loses all dynamically-registered plugins and their configurations. Enterprise deployments need the system to come back up in the same state it was in.

## Decision

We introduce a **plugin lifecycle management system** with three capabilities: dynamic registration, filtered event subscriptions, and persistent state.

### 1. Dynamic Plugin Registration at Runtime

Plugins can be registered and unregistered while the MCP server is running via:
- A `register_plugin` MCP tool (for AI agents and admin clients)
- A `PluginRegistry.register()` / `unregister()` API (for programmatic use)

Unregistering a plugin:
- Removes its tools from the MCP tool catalog
- Removes it from the processor and observer broadcast lists
- Does NOT delete its data from the database — documents and weights persist

Registration requires the plugin to be loadable: its module path must be importable in the server's Python environment.

### 2. Filtered Event Subscriptions (Topic-Based + Fire Hose)

Observers can optionally declare which events they care about:

```python
class AuditPlugin(IngestObserver):
    @property
    def event_filter(self) -> EventFilter | None:
        """Return None for fire hose (all events). Return EventFilter to subscribe to specific topics."""
        return EventFilter(
            plugins=["java_plugin"],
            record_types=["code_signature"]
        )
```

**Key design: opt-in filtering, not mandatory.**
- `event_filter` returns `None` (the default) → observer gets every event (fire hose)
- `event_filter` returns an `EventFilter` → observer only gets matching events

This is backward compatible — existing observers that don't override `event_filter` continue to receive everything. A filter given at registration takes the place of the plugin's own.

The pipeline applies filters during Phase 2 broadcast:
```python
for observer in registry.get_ingest_observers():
    event_filter = registry.get_event_filter(observer)  # from registration, or the plugin's own
    if event_filter is None:
        await observer.on_ingest_complete(all_events)
    elif filtered_events := apply_filter(event_filter, all_events):
        await observer.on_ingest_complete(filtered_events)
```

### 3. Plugin State Persistence

A `registered_plugins` table in `system.sqlite` stores the plugin roster and configuration:

```sql
CREATE TABLE registered_plugins (
    plugin_name TEXT PRIMARY KEY,
    plugin_type TEXT NOT NULL,           -- 'tool_provider', 'ingest_processor', 'ingest_observer', or combinations
    module_path TEXT NOT NULL,           -- Python import path for the plugin class
    config JSON,                         -- Plugin-specific configuration
    event_filter JSON,                   -- Serialized EventFilter (null = the plugin's own event_filter)
    semantic_types JSON,                 -- Semantic types that the plugin processes
    supported_media_types JSON,          -- Overrides the plugin's own media types
    enabled INTEGER DEFAULT 1,           -- 0 after unregister_plugin; such a plugin is not loaded on startup
    registered_at TEXT NOT NULL DEFAULT (datetime('now'))
);
```

On startup, the system:
1. Loads hardcoded "core" plugins (MarkdownPlugin, RetrievalPlugin, etc.) as today. MarkdownPlugin is left out if the table has a row for it, which it gets when it is unregistered
2. Reads `registered_plugins` table for dynamically-registered plugins
3. Imports and instantiates each one
4. Registers them with the `PluginRegistry`

This means the system comes back up in the same state after a restart.

### 4. EventFilter Data Model

```python
@dataclass
class EventFilter:
    plugins: list[str] | None = None         # Filter by source plugin names
    record_types: list[str] | None = None    # Filter by record type names
    semantic_types: list[str] | None = None  # Filter by the input's semantic types
```

- All `None` = fire hose (match everything)
- One set = filter on that dimension
- Several set = intersection (must match each)

Same semantics as our existing query filters — consistent across the system.

## Alternatives Considered

### 1. Configuration file instead of database persistence

Store the plugin roster in a YAML/JSON config file.

**Rejected because:**
- Config files require filesystem access patterns that may vary across deployment environments.
- The database is already our single persistence layer — adding a config file introduces a second source of truth.
- SQL queries make it easy to inspect and manage registered plugins.

### 2. Mandatory event filtering (no fire hose option)

Require every observer to declare an `EventFilter`.

**Rejected because:**
- Breaks backward compatibility — every existing observer would need changes.
- Some observers legitimately need all events (e.g., a logging/audit observer).
- Opt-in filtering is simpler and covers both use cases.

### 3. External plugin discovery via file system scanning

Automatically discover plugins by scanning a `plugins/` directory.

**Deferred (not rejected):** This is valuable for enterprise deployments but adds complexity around class loading, dependency isolation, and security. The `module_path` approach in the persistence table is a stepping stone — it uses Python's import system, which is well-understood. File system scanning can be layered on later.

## Consequences

### Positive

- **True plugin architecture.** Plugins can be added at runtime without server restart.
- **Efficient at scale.** Observers only process events they care about.
- **Persistent state.** Power cycle doesn't lose plugin configuration.
- **Backward compatible.** Existing hardcoded plugins and fire-hose observers work unchanged.

### Negative

- **Dynamic loading complexity.** Importing plugins by module path at runtime introduces potential for import errors, missing dependencies, and class loading issues. Mitigated by validation on registration.
- **Unregister edge cases.** Unregistering a plugin while it's mid-ingestion takes effect at once: its tools are gone and it gets nothing new, while the processing it has already started runs to its end.
- **State divergence risk.** If someone edits the `registered_plugins` table directly, the runtime state and persisted state may diverge. Mitigated by always using the API/tools, not raw SQL.

### Neutral

- Core plugins (Markdown, Retrieval, Ingestion, Discovery, Feedback, Lifecycle, Tenant) remain hardcoded in `cli.py`. The persistence table is for dynamically-added plugins, and for the Markdown plugin once it was unregistered. The other core plugins are back after a restart, because Team Mind can't be managed without them.
- The `EventFilter` model mirrors the existing filter patterns in `StorageAdapter` and `RecordTypeDiscoveryPlugin` — consistent API design.
