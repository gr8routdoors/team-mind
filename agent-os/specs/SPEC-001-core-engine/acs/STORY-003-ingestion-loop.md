# STORY-003: URI-based Bundle Ingestion Loop — Acceptance Criteria

> ACs for the event-driven ingestion pipeline that packages URIs into Bundles and broadcasts them.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Successful Broadcast | Happy path |
| AC-002 | Unsupported URIs | Validation |
| AC-003 | Empty Bundle Prevention | Edge case |

---

## Acceptance Criteria

### AC-001: Successful Broadcast

**Given** a `PluginRegistry` with two active processors that are enabled for the semantic types of a request
**When** a user submits a list of valid URIs (e.g., `['file:///docs/a.md', 'file:///docs/b.md']`) for ingestion
**Then** each of the two gets an `IngestionBundle` of its own through `.process_bundle()`, with the URIs whose media type it supports
**And** a processor that isn't enabled for those semantic types, or that supports none of the URIs, isn't called

---

### AC-002: Unsupported URIs

**Given** an ingestion request
**When** a user submits, without inline `content`, a URI that can't be parsed (e.g., `http://[bad`) or one with a scheme that no resolver supports (e.g., `unknown://xyz`)
**Then** the item is listed in the bundle's `failures` with a clear reason
**And** the other items of the request are still ingested

---

### AC-003: Empty Bundle Prevention

**Given** an ingestion request for a directory
**When** the directory URI contains no valid or supported actual files
**Then** the ingestion pipeline detects the empty state
**And** immediately returns a successful "No-Op" without broadcasting an empty bundle to plugins
