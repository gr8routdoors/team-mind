# STORY-006: Migrate Existing Plugins to Record Types — Acceptance Criteria

> ACs for updating MarkdownPlugin and other storage-writing plugins to use formal record types, and ensuring MCP tools surface multi-value filtering.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | MarkdownPlugin Declares Record Type | Happy path |
| AC-002 | MarkdownPlugin Passes Plugin and Record Type on Save | Happy path |
| AC-003 | Semantic Search Accepts Plugin and Record Type Filters | Happy path |
| AC-004 | Semantic Search Multi-Value Filters | Happy path |
| AC-005 | Results Include Plugin and Record Type | Integration |
| AC-006 | Existing Tests Continue to Pass | Regression |

---

## Acceptance Criteria

### AC-001: MarkdownPlugin Declares Record Type

**Given** the `MarkdownPlugin` class
**When** its `record_types` property is accessed
**Then** it returns a list containing a `RecordTypeSpec` with `name="markdown_chunk"`
**And** the spec includes a description and schema describing the chunk metadata

---

### AC-002: MarkdownPlugin Passes Plugin and Record Type on Save

**Given** the `MarkdownPlugin` is processing a markdown bundle
**When** it calls `storage.save_payload`
**Then** it passes `plugin="markdown_plugin"` and `record_type="markdown_chunk"` as arguments

---

### AC-003: Semantic Search Accepts Plugin and Record Type Filters

**Given** the `semantic_search` MCP tool
**When** called with optional `plugins` and/or `record_types` list parameters
**Then** results are scoped to only documents matching the provided filters
**And** omitting the parameters returns results across all plugins and record types

---

### AC-004: Semantic Search Multi-Value Filters

**Given** documents from plugins `"plugin_a"` and `"plugin_b"` with record types `"type_x"` and `"type_y"`
**When** `semantic_search` is called with `plugins=["plugin_a", "plugin_b"]` and `record_types=["type_x"]`
**Then** results include documents from both plugins but only with `record_type = "type_x"`

---

### AC-005: Results Include Plugin and Record Type

**Given** documents stored with explicit plugin and record type fields (the record type was called doctype until SPEC-009)
**When** `semantic_search` returns results
**Then** each result has `plugin` and `record_type` as fields of its own, next to its `metadata`
**And** consumers can distinguish record types in the results

---

### AC-006: Existing Tests Continue to Pass

**Given** the changes to MarkdownPlugin and StorageAdapter
**When** the full SPEC-001 test suite is executed
**Then** all existing tests pass without modification or with minimal backward-compatible updates
