# SPEC-014 — Coverage Matrix

| Story | Happy | Validation | Business rule | Edge | Integration |
|-------|-------|------------|---------------|------|-------------|
| STORY-001 Refuse what not every store can keep | AC-006 | AC-002, AC-003, AC-004 | AC-007 | AC-001 | AC-005 |
| STORY-002 Open a Postgres database | AC-001, AC-007 | AC-004, AC-005, AC-010 | AC-003, AC-006 | AC-002, AC-008 | AC-009 |
| STORY-003 Save, find, rate and delete records | AC-001 | AC-007, AC-008 | AC-002, AC-003, AC-004, AC-005, AC-012 | AC-006, AC-009, AC-010, AC-011 | — |
| STORY-004 Replace sources and look after the vectors | AC-001 | — | AC-002, AC-005, AC-006, AC-008 | AC-003, AC-004, AC-007 | AC-009 |
| STORY-005 Run Team Mind on Postgres | AC-004 | AC-003, AC-005, AC-010, AC-011 | AC-002, AC-008 | AC-006, AC-007 | AC-001, AC-009 |
| STORY-006 Remove SQLite | AC-001 | AC-003 | AC-002, AC-004 | — | — |
| STORY-007 Bring the documents up to date | — (no BDD) | — | — | — | — |

The shared storage tests in `tests/core/storage/` carry most of the behavior. The criteria name what they don't cover yet, or what only Postgres can show.

Each test names its criterion, as the other specs' tests do. The list of tests is added here as they are written.
