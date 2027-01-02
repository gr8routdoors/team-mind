# SPEC-004: Relevance Weighting System

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

Adds platform-managed relevance weighting to Team Mind's retrieval system. Documents gain or lose value based on usage feedback and time-based decay. The platform handles all scoring math; plugins influence it by declaring decay policies on their record types and receiving weighted results automatically.

## Scope

**In scope:**
- Technical spike: validate sqlite-vec composite scoring feasibility.
- `doc_weights` table with usage_score, signal_count, timestamps, tombstone flag, and decay half-life.
- `feedback_log` table, which keeps every feedback call with its reason.
- Weighted signal model (+5 to -5 magnitude, averaged into the score, plus tombstone).
- `provide_feedback` MCP tool for AI agents and humans, and `list_feedback` to read the feedback back.
- Decay policy via `decay_half_life_days` on RecordTypeSpec.
- Composite scoring integration into `retrieve_by_vector_similarity`.
- Weight creation during ingestion (auto-populated from the decay policy of the record type, which later writes copy again).

**Out of scope:**
- Semantic deduplication (separate spec).
- Feedback analytics / dashboards.
- Multi-dimensional weighting (e.g., separate scores for accuracy vs. relevance).
- Periodic background decay recalculation (decay is computed at query time).

## Context

**References:**
- `agent-os/context/architecture/ADRs/ADR-003-relevance-weighting.md` — Design rationale, signal model, alternatives.
- `agent-os/product/roadmap.md` — Phase 2: Intelligence & Weighting.
- `agent-os/product/mission.md` — Usage-Based Reliability as key differentiator.

## Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Spike first | Build directly vs spike | sqlite-vec composite scoring is the make-or-break risk. Must validate before writing production code. |
| Platform-managed weights | Platform vs per-plugin | Every plugin gets weighting for free. Consistent scoring across record types. |
| Magnitude signals (-5 to +5) | Binary ±1 vs magnitude | Captures nuance: "slightly useful" vs "canonical" vs "harmful." Safe in installed-instance model. |
| Separate weights table | On documents row vs separate table | Clean separation, independent evolution, no bloat on documents table. |
| Tombstone over delete | Delete vs flag | Preserves audit trail, is reversible, doesn't require re-ingestion to undo. |

## Stories

See `stories.yml` for current status.

| ID | Story | Status |
|----|-------|--------|
| STORY-001 | Spike: sqlite-vec Composite Scoring Feasibility | passing |
| STORY-002 | Doc Weights Table & Ingestion Hook | passing |
| STORY-003 | Provide Feedback MCP Tool | passing |
| STORY-004 | Decay Policy on RecordTypeSpec | passing |
| STORY-005 | Composite Scoring in Retrieval | passing |
| STORY-006 | Tombstone Support | passing |
| STORY-007 | Cumulative Moving Average Scoring | passing |
| STORY-008 | Document Update and Deletion | passing |

**Note:** Stories 002-006 follow the recommendation of the spike (STORY-001): scoring happens in SQL.
