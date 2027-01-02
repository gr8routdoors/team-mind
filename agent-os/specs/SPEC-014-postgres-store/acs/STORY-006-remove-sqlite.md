# STORY-006: Remove SQLite — Acceptance Criteria

> Postgres is the only store.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | No trace of SQLite is left | Happy path |
| AC-002 | Only the Postgres store knows about Postgres | Business rule |
| AC-003 | Each replaced test is accounted for | Validation |
| AC-004 | A source has one version | Business rule |

---

## Acceptance Criteria

### AC-001: No trace of SQLite is left

**Given** the code, its docstrings, the tests, dependencies, type stubs, lock file and README
**When** they are searched for `sqlite`
**Then** nothing is found.

---

### AC-002: Only the Postgres store knows about Postgres

**Given** every module outside `storage/postgres/`
**When** its imports are checked by a test
**Then** none imports `psycopg`, and only the command line imports the Postgres store.

---

### AC-003: Each replaced test is accounted for

**Given** the list in `replaced-tests.md`
**When** SQLite's tests are deleted
**Then** each one that the list replaces has its named successor, which passes.

---

### AC-004: A source has one version

**Given** `StoredSource` with `version` in place of `versions`
**When** sources are ingested, updated and replaced
**Then** everything works as before.
