# STORY-002: Open a Postgres database — Acceptance Criteria

> Postgres is part of the checks. Team Mind can connect to it, make its tables, and keep tenants and added plugins in it.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | An empty database is made ready | Happy path |
| AC-002 | Two programs open an empty database at once | Edge case |
| AC-003 | An ordinary user is enough where pgvector is on | Business rule |
| AC-004 | What can't be used is refused | Validation |
| AC-005 | An address is read without giving away its password | Validation |
| AC-006 | A server on another computer is asked for encryption | Business rule |
| AC-007 | Tenants and plugins pass the shared tests | Happy path |
| AC-008 | Look-alike tenants don't both get in | Edge case |
| AC-009 | The speed of a search is measured | Integration |

---

## Acceptance Criteria

### AC-001: An empty database is made ready

**Given** an empty Postgres database
**When** the store opens it
**Then** it has the tables, and the tenant "default"
**And** opening it again changes nothing and waits for nobody's lock.

---

### AC-002: Two programs open an empty database at once

**Given** an empty database
**When** two stores open it at the same moment
**Then** both succeed, and everything in it is there once.

---

### AC-003: An ordinary user is enough where pgvector is on

**Given** a database where an administrator has switched on pgvector, in any schema, and a user who may only create things in it
**When** that user's store opens it
**Then** it works as for an administrator.

---

### AC-004: What can't be used is refused

**Given** a database where pgvector is missing, or may not be switched on, or whose text isn't UTF-8, or whose tables are from a newer Team Mind
**When** the store opens it
**Then** the error says which of these it is and what to do
**And** the database is as it was.

---

### AC-005: An address is read without giving away its password

**Given** addresses with a password that has `/`, `@`, `:`, `#`, `%` or a space in it, escaped and unescaped, and addresses that are no addresses
**When** each is opened, and the connection fails
**Then** no message, log line or exception has any part of the password in it, its `__cause__` included
**And** an address that can't be read is refused with a hint about `%2F` and `%40`.

---

### AC-006: A server on another computer is asked for encryption

**Given** addresses of this computer and of another one, with and without `sslmode` and `PGSSLMODE`
**When** the connection's options are put together
**Then** only the other computer's address without either gets `sslmode=require`.

---

### AC-007: Tenants and plugins pass the shared tests

**Given** the shared tests in `test_tenants_and_plugins.py`, apart from the one about records
**When** they run on Postgres
**Then** they pass.

---

### AC-008: Look-alike tenants don't both get in

**Given** two programs that add the tenants "Acme" and "acme" at the same moment
**When** both are done
**Then** one of them is refused.

---

### AC-009: The speed of a search is measured

**Given** 100,000 records in each of two tenants
**When** the 40 nearest records are looked for in one of them, 50 times, with and without a filter that half the records pass
**Then** the median time on GitHub's runner is at most one second
**And** the numbers are in `design.md`
**And** if it takes longer, the build stops and the design is changed first.
