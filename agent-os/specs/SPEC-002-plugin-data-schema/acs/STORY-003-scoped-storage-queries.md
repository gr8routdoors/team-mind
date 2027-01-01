# STORY-003: Scoped Storage Queries — Acceptance Criteria

> ACs for extending vector similarity search with plugin and record type filter lists.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Unfiltered Search Returns All | Happy path |
| AC-002 | Filter by Single Record Type | Happy path |
| AC-003 | Filter by Multiple Record Types | Happy path |
| AC-004 | Filter by Single Plugin | Happy path |
| AC-005 | Filter by Multiple Plugins | Happy path |
| AC-006 | Combined Plugin and Record Type Filter | Integration |
| AC-007 | Empty Filter List Returns Nothing | Edge case |
| AC-008 | Filters with a KNN Limit | Edge case |

---

## Acceptance Criteria

### AC-001: Unfiltered Search Returns All

**Given** documents from multiple plugins and record types exist in storage
**When** `retrieve_by_vector_similarity` is called with no `plugins` or `record_types` filters
**Then** results include documents from all plugins and record types
**And** results are ordered by vector similarity

---

### AC-002: Filter by Single Record Type

**Given** documents with record types `"type_a"` and `"type_b"` exist
**When** `retrieve_by_vector_similarity` is called with `record_types=["type_a"]`
**Then** only documents with `record_type = "type_a"` are returned

---

### AC-003: Filter by Multiple Record Types

**Given** documents with record types `"type_a"`, `"type_b"`, and `"type_c"` exist
**When** `retrieve_by_vector_similarity` is called with `record_types=["type_a", "type_b"]`
**Then** only documents with `record_type` in `("type_a", "type_b")` are returned
**And** documents with `record_type = "type_c"` are excluded

---

### AC-004: Filter by Single Plugin

**Given** documents from plugins `"plugin_x"` and `"plugin_y"` exist
**When** `retrieve_by_vector_similarity` is called with `plugins=["plugin_x"]`
**Then** only documents from `plugin = "plugin_x"` are returned

---

### AC-005: Filter by Multiple Plugins

**Given** documents from plugins `"plugin_x"`, `"plugin_y"`, and `"plugin_z"` exist
**When** `retrieve_by_vector_similarity` is called with `plugins=["plugin_x", "plugin_y"]`
**Then** only documents from those two plugins are returned

---

### AC-006: Combined Plugin and Record Type Filter

**Given** documents across multiple plugins and record types exist
**When** `retrieve_by_vector_similarity` is called with `plugins=["plugin_x"]` and `record_types=["type_a"]`
**Then** only documents matching BOTH `plugin = "plugin_x"` AND `record_type = "type_a"` are returned

---

### AC-007: Empty Filter List Returns Nothing

**Given** documents exist in storage
**When** `retrieve_by_vector_similarity` is called with `record_types=[]` (empty list)
**Then** no results are returned
**And** no error is raised

---

### AC-008: Filters with a KNN Limit

**Given** 10 documents exist: 5 with `record_type="type_a"` and 5 with `record_type="type_b"`
**When** `retrieve_by_vector_similarity` is called with `limit=5` and `record_types=["type_a"]`
**Then** results are the 5 `record_type="type_a"` documents

> **Implementation note:** the filters pick the candidates of the KNN search
> (`v.id IN (SELECT ...)`), so a search returns fewer than `limit` documents only
> when fewer match.
