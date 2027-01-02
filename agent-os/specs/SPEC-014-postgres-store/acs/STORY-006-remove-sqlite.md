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

**Given** the code, tests, dependencies, type stubs and lock file
**When** they are searched for `sqlite`
**Then** nothing is found, outside of old specs, decision records and release notes.

---

### AC-002: Only the Postgres store knows about Postgres

**Given** every module outside `storage/postgres/`
**When** its imports and texts are checked by a test
**Then** none imports `psycopg` or holds SQL, and only the command line names `PostgresStorage`.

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
