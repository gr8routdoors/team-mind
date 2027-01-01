# STORY-005: Record Type Discovery MCP Tool — Acceptance Criteria

> ACs for the RecordTypeDiscoveryPlugin that exposes `list_record_types` as an MCP tool.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Tool Registered | Happy path |
| AC-002 | Returns All Record Types | Happy path |
| AC-003 | Filter by Single Plugin | Happy path |
| AC-004 | Filter by Multiple Plugins | Happy path |
| AC-005 | Filter by Record Type Names | Happy path |
| AC-006 | Combined Plugin and Record Type Filters | Integration |
| AC-007 | Response Structure | Validation |
| AC-008 | No Record Types Registered | Edge case |

---

## Acceptance Criteria

### AC-001: Tool Registered

**Given** the `RecordTypeDiscoveryPlugin` is registered with the `PluginRegistry`
**When** an MCP client requests the list of available tools
**Then** `list_record_types` appears in the tools list
**And** it includes a description and input schema

---

### AC-002: Returns All Record Types

**Given** multiple plugins have been registered with various record types
**When** `list_record_types` is called with no arguments
**Then** the response includes every record type from every registered plugin

---

### AC-003: Filter by Single Plugin

**Given** plugins `"alpha"` and `"beta"` are registered with record types
**When** `list_record_types` is called with `plugins=["alpha"]`
**Then** only record types from `"alpha"` are returned
**And** record types from `"beta"` are excluded

---

### AC-004: Filter by Multiple Plugins

**Given** plugins `"alpha"`, `"beta"`, and `"gamma"` are registered with record types
**When** `list_record_types` is called with `plugins=["alpha", "gamma"]`
**Then** record types from both `"alpha"` and `"gamma"` are returned
**And** record types from `"beta"` are excluded

---

### AC-005: Filter by Record Type Names

**Given** plugins declare record types `"type_a"`, `"type_b"`, and `"type_c"`
**When** `list_record_types` is called with `record_types=["type_a", "type_b"]`
**Then** only record type specs with those names are returned
**And** `"type_c"` is excluded

---

### AC-006: Combined Plugin and Record Type Filters

**Given** multiple plugins each declare multiple record types
**When** `list_record_types` is called with `plugins=["alpha"]` and `record_types=["type_a"]`
**Then** only record types matching BOTH filters are returned

---

### AC-007: Response Structure

**Given** a plugin declares a record type with name, description, and schema
**When** `list_record_types` is called
**Then** each entry in the response includes `plugin`, `name`, `description`, and `schema` fields
**And** the response is valid JSON

---

### AC-008: No Record Types Registered

**Given** no plugins have declared any record types
**When** `list_record_types` is called
**Then** an empty list is returned
**And** no error is raised
