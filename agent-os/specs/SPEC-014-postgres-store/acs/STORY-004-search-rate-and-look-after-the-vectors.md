# STORY-004: Search, rate and look after the vectors — Acceptance Criteria

> The Postgres store does all that the interface promises.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Every shared test passes on both stores | Happy path |
| AC-002 | Filters never leave a search short | Business rule |
| AC-003 | A filter compares as it does in Python | Business rule |
| AC-004 | No call reaches another tenant | Business rule |
| AC-005 | Two ratings at once both count | Edge case |
| AC-006 | Team Mind and Postgres rank alike | Business rule |
| AC-007 | Records can be embedded anew while others write | Integration |

---

## Acceptance Criteria

### AC-001: Every shared test passes on both stores

**Given** all shared storage tests
**When** they run on SQLite and on Postgres
**Then** they pass, and no list of exceptions is left.

---

### AC-002: Filters never leave a search short

**Given** 5,000 records, of which the 40 that pass the filter are the farthest from what is searched for, and others nearer that are hidden
**When** the 40 nearest are searched for with that filter
**Then** all 40 come back, nearest first.

---

### AC-003: A filter compares as it does in Python

**Given** records with the field 3, 3.0, "3", true, a text with a NUL character, a text of 5 MB, a list and an object
**When** each of these values is filtered by
**Then** 3 and 3.0 find each other, and every other text, number and true only itself
**And** a list or an object is never found by a filter.

---

### AC-004: No call reaches another tenant

**Given** two tenants with the same sources, ratings and hidden marks
**When** each method of `RecordStore` is called on one of them
**Then** the other is as it was, and nothing of it is in an answer
**And** the test fails if the interface has a method that it doesn't call.

---

### AC-005: Two ratings at once both count

**Given** a record
**When** two programs rate it at the same moment
**Then** its score is the average of both, and the log has both.

---

### AC-006: Team Mind and Postgres rank alike

**Given** records with every mix of score, age and time to fade
**When** they are ranked by score in Postgres and by `scoring.py`
**Then** the order is the same.

---

### AC-007: Records can be embedded anew while others write

**Given** a store that is being reindexed
**When** another program saves and deletes records
**Then** each ends up with the right vector, and no connection is held while texts are embedded.
