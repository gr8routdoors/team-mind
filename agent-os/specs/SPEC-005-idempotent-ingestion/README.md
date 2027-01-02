# SPEC-005: Idempotent Ingestion with Content Hashing

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

Makes ingestion aware of previously-ingested content by providing plugins with structured context about each URI: whether it's been seen before, the content hash and plugin version stored last time, and the IDs of existing rows. Plugins compare the hash with the content they read, and make intelligent decisions — skip unchanged content, re-process with a new plugin version, or wipe and replace stale data.

## Scope

**In scope:**
- `content_hash` column on the `documents` table (SHA-256 of the stored payload for a record from `write_record`, or of the source text for the parent document of MarkdownPlugin).
- `plugin_version` column on the `documents` table (set by the ingesting plugin).
- `version` property on `IngestProcessor` interface (optional, defaults to `"0.0.0"`).
- `IngestionContext` dataclass passed to processors alongside each URI during ingestion.
- URI lookup at ingest time: detect existing rows for the same URI + plugin + record type.
- Content hash comparison: the platform passes on the stored hash, and the plugin compares it with the content it reads.
- Plugin version comparison: flag whether the processing plugin version has changed.
- Update MarkdownPlugin to skip unchanged content (idempotent optimization).

**Out of scope:**
- Semantic similarity-based deduplication (different URIs with similar content).
- Automatic migration of old-version documents (plugins decide their own migration strategy).
- Content hash enforcement (hash is computed and stored, not validated on read).

## Context

**References:**
- `agent-os/context/architecture/ADRs/ADR-003-relevance-weighting.md` — Weighting system that benefits from stable document IDs across re-ingestion.
- `agent-os/specs/SPEC-004-relevance-weighting/` — `update_payload` (called by `write_record` since SPEC-012) and `delete_by_uri` provide the primitives for acting on the context.
- `agent-os/context/architecture/plugin-developer-guide.md` — Explains the ingestion context to plugin authors.

## Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Platform provides context, plugins decide | Platform auto-dedup vs platform-provides-context | Different plugins have different idempotency needs. A deterministic parser can skip; a non-deterministic analyzer may re-process. Let plugins choose. |
| SHA-256 content hash | MD5 vs SHA-256 vs xxHash | SHA-256 is standard, collision-resistant, and fast enough for our scale. Not a security hash — just content identity. |
| Plugin version on document row | Version in metadata vs dedicated column | Dedicated column enables efficient queries ("find all docs from plugin v1.x") without JSON parsing. |
| Version as string | Semver vs integer vs string | String is the most flexible. Plugins can use semver, date-based, or any format. Platform doesn't parse it — just stores and compares. |

## Stories

See `stories.yml` for current status.

| ID | Story | Status |
|----|-------|--------|
| STORY-001 | Content Hash & Plugin Version Columns | passing |
| STORY-002 | Plugin Version Property | passing |
| STORY-003 | IngestionContext & URI Lookup | passing |
| STORY-004 | Two-Phase Pipeline Provides Context | passing |
| STORY-005 | MarkdownPlugin Idempotent Optimization | passing |
| STORY-006 | Update Documentation | passing |
