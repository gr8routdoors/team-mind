# STORY-003: Save, find, rate and delete records — Acceptance Criteria

> Everything on Postgres but replacing whole sources, sent texts and the upkeep of vectors.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | The shared tests pass | Happy path |
| AC-002 | Filters never leave a search short | Business rule |
| AC-003 | Writes to one tenant take turns | Business rule |
| AC-004 | Reading never waits | Business rule |
| AC-005 | A filter compares value and type | Business rule |
| AC-006 | A step that fails halfway leaves nothing | Edge case |
| AC-007 | No row can link two tenants | Validation |
| AC-008 | Characters that a text can't have are refused | Validation |
| AC-009 | A long URI works | Edge case |
| AC-010 | An id that can't exist is an unknown one | Edge case |
| AC-011 | Two ratings at once both count | Edge case |
| AC-012 | Team Mind and Postgres rank alike | Business rule |

---

## Acceptance Criteria

### AC-001: The shared tests pass

**Given** the shared tests about saving, reading, searching, rating and deleting
**When** they run on Postgres
**Then** they pass
**And** only those that need a call of the next story are expected to fail.

---

### AC-002: Filters never leave a search short

**Given** 5,000 records, of which the 40 that pass the filter are the farthest from what is searched for, and others nearer that are hidden
**When** the 40 nearest are searched for with that filter
**Then** all 40 come back, nearest first.

---

### AC-003: Writes to one tenant take turns

**Given** a program in the middle of a write to a tenant
**When** another one writes to the same tenant, and a third to another tenant
**Then** the third doesn't wait
**And** the second waits, and then sees what the first stored
**And** if the first takes longer than 10 seconds, the second gets a `StorageError` and has changed nothing.

---

### AC-004: Reading never waits

**Given** four writes of one program to different tenants, none of them finished
**When** records are read, also those of these tenants
**Then** the answer comes at once, with what was there before.

---

### AC-005: A filter compares value and type

**Given** records with the field 3, 3.0, "3", true, a text with a NUL character, a text of 5 MB, a list and an object
**When** each of these values is filtered by
**Then** 3 and 3.0 find each other, and every other text, number and true only itself
**And** a list or an object is never found by a filter.

---

### AC-006: A step that fails halfway leaves nothing

**Given** a save, a rating and a deletion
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
**When** it is saved, and then looked for
**Then** saving it is a `StorageError` that says which character it is, and nothing has changed
**And** looking for it finds nothing.

---

### AC-009: A long URI works

**Given** two URIs of 10,000 characters that differ in the last one
**When** both are saved and looked up
**Then** each is found by itself.

---

### AC-010: An id that can't exist is an unknown one

**Given** an id of 2 to the power of 80
**When** it is read, rated, deleted or given as a parent
**Then** the outcome is the same as for any unknown id.

---

### AC-011: Two ratings at once both count

**Given** a record
**When** two programs rate it at the same moment
**Then** its score is the average of both, and the log has both.

---

### AC-012: Team Mind and Postgres rank alike

**Given** records with every mix of score, age and time to fade, some of them faded long ago
**When** they are ranked by score in Postgres and by `scoring.py`
**Then** the order is the same.
