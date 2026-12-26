# SPEC-008: Semantic Type Routing (Phase A — Additive)

## Overview

Introduces the three-type model (semantic type, media type, record type) and semantic-type-based routing to the ingestion pipeline. This is Phase A — all additive changes, no renames. Phase B (rename doctype → record_type) was completed as SPEC-009.

## Scope

**In scope:**
- `semantic_type` and `media_type` columns on the `documents` table.
- `semantic_types` field on `IngestionBundle` (set by caller, propagated to plugins).
- `semantic_types` field on `IngestionEvent` (set by processor, propagated to observers).
- `semantic_types` field on `EventFilter` (observers can filter by semantic type).
- `supported_media_types` property on `IngestProcessor` (declares parsing capabilities).
- `semantic_types` and `supported_media_types` columns on `registered_plugins` table.
- Registration-time semantic type configuration (to change it, register the plugin again with other types; for the built-in markdown plugin, edit `~/.team-mind.toml` and restart, or unregister it and register it again).
- Pipeline routes to plugins registered for any of the bundle's semantic types, and to wildcard plugins.
- Pipeline filters URIs within a bundle by plugin's supported media types.
- `ingest_documents` MCP tool accepts a `semantic_types` list, and the CLI a repeatable `--semantic-type` flag.
- Update MarkdownPlugin with `supported_media_types` and semantic type awareness.
- Update documentation.

**Out of scope:**
- Rename doctype → record_type (Phase B, completed in SPEC-009).
- Meta-plugins / chained processing (future roadmap item).
- Auto-detection of semantic type from content (caller must specify).

## Context

**References:**
- `agent-os/context/architecture/ADRs/ADR-007-semantic-type-routing.md` — Full design rationale.
- `agent-os/context/architecture/ADRs/ADR-006-reliability-seeding.md` — Reliability seeding interacts with semantic type context.

## Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Additive first, rename later | All-at-once vs phased | Isolates new functionality from mechanical refactor. Reduces risk. |
| Semantic type on bundle, not per-URI | Per-URI vs per-bundle | A bundle represents a single ingestion request with one semantic context. Individual URIs within may have different media types but share the semantic types. |
| Media type auto-detected from extension | Explicit only vs auto-detect | File extensions are a reliable heuristic. For a text sent by value, the caller declares the media type. |
| Wildcard plugins only when no semantic type | Require semantic type vs broadcast vs wildcard only | Without a semantic type, only plugins enabled with `["*"]` get the bundle. The built-in markdown plugin is one of them by default. |

## Stories

See `stories.yml` for current status.

| ID | Story | Status |
|----|-------|--------|
| STORY-001 | Semantic Type and Media Type Schema | passing |
| STORY-002 | Supported Media Types on IngestProcessor | passing |
| STORY-003 | Semantic Types on Plugin Registration | passing |
| STORY-004 | Semantic Type on IngestionBundle and IngestionEvent | passing |
| STORY-005 | Pipeline Semantic Type Routing | passing |
| STORY-006 | EventFilter Semantic Type Support | passing |
| STORY-007 | MCP Tool and CLI Semantic Type Parameter | passing |
| STORY-008 | MarkdownPlugin Media Type and Semantic Type Awareness | passing |
| STORY-009 | Update Documentation | passing |
