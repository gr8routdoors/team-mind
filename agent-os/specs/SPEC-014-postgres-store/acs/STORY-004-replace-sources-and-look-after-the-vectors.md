# STORY-004: Replace sources and look after the vectors — Acceptance Criteria

> The Postgres store does all that the interface promises.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Every shared test passes on both stores | Happy path |
| AC-002 | The same revision can't be replaced twice | Business rule |
| AC-003 | A document and its segments are of one version | Edge case |
| AC-004 | A replacement that fails halfway leaves the old version | Edge case |
| AC-005 | No call reaches another tenant | Business rule |
| AC-006 | A source with thousands of segments is replaced quickly | Business rule |
| AC-007 | A document goes with everything below it (Postgres only) | Edge case |
| AC-008 | A document that becomes a record of its own has a score (Postgres only) | Business rule |
| AC-009 | Records can be embedded anew while others write | Integration |

---

## Acceptance Criteria

### AC-001: Every shared test passes on both stores

**Given** all shared storage tests
**When** they run on SQLite and on Postgres
**Then** they pass, and the rule about tests that are expected to fail is gone.

---

### AC-002: The same revision can't be replaced twice

**Given** two programs that have both read the same source
**When** both replace it at the same moment
**Then** one succeeds, and the other gets a `SourceChangedError`
**And** no segment of the second is stored.

---

### AC-003: A document and its segments are of one version

**Given** a source that is replaced again and again
**When** it is read at the same time
**Then** each answer has the segments of its own document, all of them.

---

### AC-004: A replacement that fails halfway leaves the old version

**Given** a source that is being replaced
**When** the connection is cut in the middle of it, or the call is cancelled
**Then** the old version is there, whole
**And** the next replacement works.

---

### AC-005: No call reaches another tenant

**Given** two tenants with the same sources, ratings and hidden marks
**When** each method of `RecordStore` is called on one of them
**Then** the other is as it was, and nothing of it is in an answer
**And** the test fails if the interface has a method that it doesn't call.

---

### AC-006: A source with thousands of segments is replaced quickly

**Given** a stored document with 5,000 segments, some of them rated
**When** a new version with 5,000 segments replaces it
**Then** it takes less than 5 seconds on GitHub's runner, and the feedback is taken over.

---

### AC-007: A document goes with everything below it (Postgres only)

**Given** a document whose segments have segments of their own
**When** it is deleted
**Then** all of them are gone, and the answer counts them.

---

### AC-008: A document that becomes a record of its own has a score (Postgres only)

**Given** a document that only holds its segments
**When** it is saved again as a record with a vector
**Then** it has the score of a new record, can be rated, and is found by its score.

---

### AC-009: Records can be embedded anew while others write

**Given** a store that is being reindexed
**When** another program saves and deletes records
**Then** each ends up with the right vector, and no connection is held while texts are embedded.
