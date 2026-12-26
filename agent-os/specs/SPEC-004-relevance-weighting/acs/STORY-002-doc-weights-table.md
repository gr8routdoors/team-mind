# STORY-002: Doc Weights Table & Ingestion Hook — Acceptance Criteria

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Table Created on Initialize | Happy path |
| AC-002 | Weight Row Auto-Created on Save | Happy path |
| AC-003 | Decay Half-Life Passed In by the Writer | Happy path |
| AC-004 | No Half-Life Means Null Decay | Edge case |
| AC-005 | Existing Databases Get Migration | Integration |

---

### AC-001: Table Created on Initialize

**Given** a fresh database
**When** `StorageAdapter.initialize()` is called
**Then** the `doc_weights` table exists with columns: `doc_id`, `usage_score`, `last_accessed`, `created_at`, `tombstoned`, `decay_half_life_days`

---

### AC-002: Weight Row Auto-Created on Save

**Given** an initialized StorageAdapter
**When** `save_payload` is called and creates a document
**Then** a corresponding row in `doc_weights` is created with `tombstoned=0`, `created_at` set, and `usage_score` at the `initial_score` that was passed in (since SPEC-007; 0.0 by default)
**And** a parent document, which `save_parent` creates (since SPEC-011), gets no such row

---

### AC-003: Decay Half-Life Passed In by the Writer

**Given** a record type that declares `decay_half_life_days=30`
**When** `write_record` stores a new record of that type
**Then** it passes the half-life on to the StorageAdapter, which has no registry of its own, and the `doc_weights` row has `decay_half_life_days=30`
**And** when `write_record` updates a stored record, the row gets the half-life that is declared by then

---

### AC-004: No Half-Life Means Null Decay

**Given** a `save_payload` call without `decay_half_life_days`
**When** the weight row is created
**Then** `decay_half_life_days` is NULL (no decay)

---

### AC-005: Existing Databases Get Migration

**Given** a database created before the weighting feature
**When** `StorageAdapter.initialize()` runs
**Then** the `doc_weights` table is created without error
**And** existing documents have no weight rows, and an update in place doesn't add one. Only a newly stored record gets one (a parent never does, see AC-002)
**And** `retrieve_by_vector_similarity` counts a document without a weight row as `usage_score` 0, while `retrieve_by_weight` leaves it out
