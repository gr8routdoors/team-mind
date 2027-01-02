# STORY-003: Save, replace, read and delete records — Acceptance Criteria

> Everything but searching and rating works on Postgres.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | The shared tests pass | Happy path |
| AC-002 | The same revision can't be replaced twice | Business rule |
| AC-003 | Writes to one tenant take turns | Business rule |
| AC-004 | Reading never waits | Business rule |
| AC-005 | A document and its segments are of one version | Edge case |
| AC-006 | A step that fails halfway leaves nothing | Edge case |
| AC-007 | No row can link two tenants | Validation |
| AC-008 | Characters that a text can't have are refused | Validation |
| AC-009 | A long URI works | Edge case |
| AC-010 | An id that can't exist is not found | Edge case |

---

## Acceptance Criteria

### AC-001: The shared tests pass

**Given** the shared tests about saving, reading, deleting, replacing sources and sent texts
**When** they run on Postgres
**Then** they pass, apart from steps that need a search or a rating, which wait for the next story.

---

### AC-002: The same revision can't be replaced twice

**Given** two programs that have both read the same source
**When** both replace it at the same moment
**Then** one succeeds, and the other gets a `SourceChangedError`
**And** no segment of the second is stored.

---

### AC-003: Writes to one tenant take turns

**Given** a program in the middle of a write to a tenant
**When** another one writes to the same tenant, and a third to another tenant
**Then** the third doesn't wait
**And** the second waits, and then sees what the first stored
**And** if the first takes longer than 10 seconds, the second gets a `StorageError` and has changed nothing.

---

### AC-004: Reading never waits

**Given** a write to a tenant that isn't finished
**When** its records are read
**Then** the answer comes at once, with what was there before.

---

### AC-005: A document and its segments are of one version

**Given** a source that is replaced again and again
**When** it is read at the same time
**Then** each answer has the segments of its own document, all of them.

---

### AC-006: A step that fails halfway leaves nothing

**Given** a save, a replacement and a deletion
**When** the connection is cut in the middle of each, or the call is cancelled
**Then** nothing has changed, and the next call works.

---

### AC-007: No row can link two tenants

**Given** a document in one tenant
**When** a segment, vector or sent text for it is written under another tenant, past the store's own code
**Then** Postgres refuses the row.

---

### AC-008: Characters that a text can't have are refused

**Given** a URI, type name or hash with a NUL character or half of a surrogate pair
**When** it is saved
**Then** a `StorageError` says which character it is, and nothing has changed.

---

### AC-009: A long URI works

**Given** two URIs of 10,000 characters that differ in the last one
**When** both are saved and looked up
**Then** each is found by itself.

---

### AC-010: An id that can't exist is not found

**Given** an id of 2 to the power of 80
**When** it is read, rated or deleted
**Then** the answer is the same as for any unknown id.
