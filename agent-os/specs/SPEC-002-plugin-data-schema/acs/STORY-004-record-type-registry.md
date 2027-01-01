# STORY-004: Record Type Registry & Catalog — Acceptance Criteria

> ACs for extending PluginRegistry with record type catalog and discovery methods.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Catalog Collects Record Types on Registration | Happy path |
| AC-002 | Get All Record Types | Happy path |
| AC-003 | Get Record Types for Plugin | Happy path |
| AC-004 | Get Plugins for Record Type | Happy path |
| AC-005 | Plugin with No Record Types | Edge case |
| AC-006 | Record Type Specs Include Plugin Name | Integration |

---

## Acceptance Criteria

### AC-001: Catalog Collects Record Types on Registration

**Given** a plugin that declares two record types
**When** the plugin is registered with the `PluginRegistry`
**Then** both record types appear in the registry's internal catalog
**And** each record type's `plugin` field is set to the registering plugin's name

---

### AC-002: Get All Record Types

**Given** three plugins are registered, declaring a total of five record types
**When** `get_record_type_catalog()` is called
**Then** all five `RecordTypeSpec` instances are returned

---

### AC-003: Get Record Types for Plugin

**Given** `"plugin_a"` declares `["type_x", "type_y"]` and `"plugin_b"` declares `["type_z"]`
**When** `get_record_types_for_plugin("plugin_a")` is called
**Then** exactly `["type_x", "type_y"]` are returned

---

### AC-004: Get Plugins for Record Type

**Given** `"plugin_a"` and `"plugin_b"` both declare a record type named `"common_type"`
**When** `get_plugins_for_record_type("common_type")` is called
**Then** both `"plugin_a"` and `"plugin_b"` are returned

---

### AC-005: Plugin with No Record Types

**Given** a plugin that does not override the `record_types` property
**When** it is registered with the `PluginRegistry`
**Then** the catalog is not modified
**And** no error is raised

---

### AC-006: Record Type Specs Include Plugin Name

**Given** a plugin named `"my_plugin"` declares a record type `"my_type"`
**When** the record type is retrieved from the catalog
**Then** the `RecordTypeSpec.plugin` field equals `"my_plugin"`
