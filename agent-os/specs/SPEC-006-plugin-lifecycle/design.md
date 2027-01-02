# SPEC-006: Plugin Lifecycle Management — Design

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

This spec adds runtime plugin management: dynamic registration/unregistration, filtered event subscriptions, and persistent plugin state. The system transitions from a compile-time plugin roster to a managed lifecycle.

## Components

| Component | Type | Change |
|-----------|------|--------|
| EventFilter | Data Model | **New** — Optional filter for observer subscriptions. |
| IngestObserver | Plugin Interface | **Extended** — `event_filter` property (default None = fire hose). |
| IngestionPipeline | Event Loop | **Extended** — Phase 2 applies filters per observer. |
| registered_plugins | Storage | **New** — Table persisting dynamic plugin roster. |
| PluginRegistry | Core Manager | **Extended** — `unregister()` method, and an event filter that can be given at registration. |
| LifecyclePlugin | Plugin | **New** — MCP tools for register/unregister/list. |
| load_plugin | Function | **New** — Imports and instantiates plugins from module paths. |

## Data Model

### EventFilter

```python
@dataclass
class EventFilter:
    plugins: list[str] | None = None
    record_types: list[str] | None = None
    semantic_types: list[str] | None = None  # SPEC-008
```

Matching semantics (same as all our other filters):
- `None` = no filter on this dimension (match all)
- `[]` = match nothing
- `["a", "b"]` = match if value in list (for semantic types: if any of the event's is in it)
- Several set = intersection (must match all of them)

### registered_plugins table

```sql
CREATE TABLE registered_plugins (
    plugin_name TEXT PRIMARY KEY,
    plugin_type TEXT NOT NULL,
    module_path TEXT NOT NULL,
    config JSON,
    event_filter JSON,
    semantic_types JSON,         -- SPEC-008
    supported_media_types JSON,  -- SPEC-008
    enabled INTEGER DEFAULT 1,
    registered_at TEXT NOT NULL DEFAULT (datetime('now'))
);
```

### IngestObserver extension

```python
class IngestObserver(ABC):
    @property
    def event_filter(self) -> EventFilter | None:
        """Override to subscribe to specific event types. None = all events."""
        return None
```

## Data Flow

### Filtered Phase 2 Broadcast

```
Phase 2 (updated):
  for each observer:
    filter = the event_filter given at registration, or else observer.event_filter
    if filter is None:
      → pass ALL events to observer (fire hose)
    else:
      → filter events by plugin/record type/semantic type match
      → if any events match, call observer.on_ingest_complete(filtered_events)
      → if no events match, skip this observer entirely
```

### Dynamic Registration Flow

```
1. Admin calls register_plugin(module_path, config?, event_filter?, semantic_types?,
   supported_media_types?)
2. LifecyclePlugin validates module_path is importable
3. LifecyclePlugin instantiates the plugin class with its config, and with the
   storage if the constructor takes it; a config that doesn't fit is an error
4. PluginRegistry.register(plugin) — tools, processor, observer all routed
5. Persisted to registered_plugins table
6. Plugin is now live — tools visible, and ingestion active if semantic_types
   were given (SPEC-008)
```

For a plugin that was added this way and is still registered, the same call changes its `semantic_types` and `supported_media_types`, at once and for later starts. What is left out stays as it is. With nothing to change, or with another `config` or `event_filter`, the call is an error. So is a call for a core plugin that is running.

### Startup Recovery Flow

```
1. Server starts, loads core plugins from cli.py (as today), but the Markdown
   plugin only if registered_plugins has no row for it
2. Reads registered_plugins WHERE enabled = 1
3. For each row:
   a. Import module_path
   b. Instantiate with config, by the same rule as in register_plugin
   c. Register with PluginRegistry, with its stored event_filter,
      semantic_types and supported_media_types
   d. On failure: log warning, skip (don't block startup)
```

The `ingest` command does the same, so these plugins take part in what the command line ingests too.

## API Contracts

### MCP Tools (LifecyclePlugin)

```
register_plugin(
    module_path: str,          # e.g., "my_plugins.travel.TravelPlugin"
    config?: dict,             # Plugin-specific config passed to constructor
    event_filter?: {           # For an observer: replaces the filter it declares
        plugins?: list[str],
        record_types?: list[str],
        semantic_types?: list[str]
    },
    semantic_types?: list[str],        # SPEC-008
    supported_media_types?: list[str]  # SPEC-008
) -> {status: "registered", plugin_name, plugin_type, tools_registered, semantic_types}
   | {status: "updated", plugin_name, semantic_types, supported_media_types}
     # For a plugin that was added with this tool before

unregister_plugin(
    plugin_name: str           # Also a core plugin; one that only has tools is back
                               # after a restart, and the Markdown plugin is not
) -> {status, plugin_name, tools_removed}  # Status is "unregistered" for an unknown name too

list_plugins() -> list[{       # Core plugins too, but none that were unregistered
    name, plugin_type, tools,
    enabled,                   # False for a processor without semantic types
    semantic_types?,           # Only for a processor
    source,                    # Always "runtime"
    event_filter?              # Only for a plugin that is nothing but an observer
}]
```

### PluginRegistry (extended)

```python
def unregister(self, plugin_name: str) -> list[str]:
    """Remove a plugin from all internal collections. Does not delete data.
    Returns list of removed tool names."""
```

## Execution Plan

### Task 1: EventFilter + Filtered Broadcast
- Define EventFilter dataclass.
- Add event_filter property to IngestObserver.
- Update pipeline Phase 2 to apply filters.
- *Stories:* STORY-001, STORY-002

### Task 2: Persistence Table
- Create registered_plugins table in TenantStorageManager.initialize(), which keeps it in `system.sqlite` (since SPEC-010).
- CRUD methods for plugin records.
- *Stories:* STORY-003

### Task 3: MCP Tools + Loader
- Build `load_plugin` (import by module_path, instantiate).
- Build LifecyclePlugin with register/unregister/list tools.
- Integrate with persistence table.
- *Stories:* STORY-004

### Task 4: Startup Recovery
- Load enabled plugins from table on server boot.
- Graceful failure handling.
- *Stories:* STORY-005

### Task 5: Documentation
- Update plugin developer guide, ADR-002, system overview.
- *Stories:* STORY-006
