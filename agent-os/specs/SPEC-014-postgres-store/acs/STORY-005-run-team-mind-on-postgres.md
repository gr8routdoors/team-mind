# STORY-005: Run Team Mind on Postgres — Acceptance Criteria

> The command line, the local database and every other test move to Postgres. This is the one step that a person notices.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | From nothing to a first search | Integration |
| AC-002 | The option goes before the variable, and that before the local database | Business rule |
| AC-003 | A password in the option is refused | Validation |
| AC-004 | The password file works | Happy path |
| AC-005 | No database answers | Validation |
| AC-006 | The database comes up late | Edge case |
| AC-007 | The database restarts while the server runs | Edge case |
| AC-008 | Each command gives its connections back | Business rule |
| AC-009 | Nothing else has changed | Integration |
| AC-010 | No test reaches a person's database | Validation |
| AC-011 | A missing test database is never overlooked | Validation |
| AC-012 | The local database is only for this computer | Validation |

---

## Acceptance Criteria

### AC-001: From nothing to a first search

**Given** a computer with Docker, uv and a copy of the repo
**When** a check in GitHub Actions follows the README: it starts the database, ingests, starts the server with exactly the client settings that the README shows, and searches through it
**Then** the search finds what was ingested.

---

### AC-002: The option goes before the variable, and that before the local database

**Given** each mix of `--database` and `TEAM_MIND_DATABASE_URL`
**When** the address is worked out
**Then** it is the first of the option, the variable and `127.0.0.1:15432`
**And** a command names the user, host, port and database that it uses, without the password.

---

### AC-003: A password in the option is refused

**Given** `--database` with a password in it, in either form of address that Postgres takes, or any other secret that Postgres's library knows
**When** a command runs
**Then** it ends with exit code 2 and points to the password file and the variables
**And** it doesn't repeat the secret.

---

### AC-004: The password file works

**Given** a password in Postgres's password file, and an address without one
**When** a command runs
**Then** it connects.

---

### AC-005: No database answers

**Given** an address where nothing answers
**When** a command runs
**Then** the reason is printed within 2 seconds
**And** the command ends after about 20 seconds with exit code 1 and no traceback
**And** for the local address, it says to run `docker compose up -d` in Team Mind's folder.

---

### AC-006: The database comes up late

**Given** a database that answers 5 seconds after the server was started
**When** an AI client starts the server
**Then** the server waits for it and then works.

---

### AC-007: The database restarts while the server runs

**Given** a running server
**When** its connections are cut, and nothing answers for a while
**Then** calls fail meanwhile with a message that has the reason
**And** they work again within 10 seconds of the database's return, without a restart of the server.

---

### AC-008: Each command gives its connections back

**Given** each command
**When** it ends, also with an error
**Then** Postgres has no connection of it left, and no pool is open.

---

### AC-009: Nothing else has changed

**Given** the tests that drive the real server and command line
**When** they run on Postgres
**Then** their expected results are the same, apart from those named in `replaced-tests.md`.

---

### AC-010: No test reaches a person's database

**Given** a computer with a database on the local address and `PGHOST` set
**When** the tests run
**Then** no test connects to either.

---

### AC-011: A missing test database is never overlooked

**Given** no Postgres for the tests
**When** the tests run
**Then** those that need it fail with one line that says how to start one, and none is skipped.

---

### AC-012: The local database is only for this computer

**Given** `compose.yaml`
**When** it is read by a test
**Then** the port is open on 127.0.0.1 alone
**And** both servers use the image that the newer of the two checks uses.
