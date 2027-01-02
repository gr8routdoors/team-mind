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
| AC-009 | A search is fast enough | Integration |
| AC-010 | A missing test database is never overlooked | Validation |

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

**Given** each row of the design's table of errors from a refused login on, a server without encryption included
**When** the store opens such a database
**Then** the error says which of these it is and what to do, without waiting
**And** the database is as it was
**And** what the checks can't set up, such as a server without pgvector, is played by the error that Postgres gives.

---

### AC-005: An address is read without giving away its password

**Given** addresses with a password that has `/`, `@`, `:`, `#`, `%` or a space in it, escaped and unescaped, and addresses that are no addresses
**When** each is opened, and the connection fails
**Then** no message, log line or exception has any part of the password in it, its `__cause__` included
**And** an address that can't be read is refused with a hint about how to write such signs.

---

### AC-006: A server on another computer is asked for encryption

**Given** addresses of this computer and of others, as a name, a number, a list or a socket, with and without `sslmode`, `sslrootcert` and a service, in the address or the environment
**When** the connection's options are put together
**Then** `sslmode=require` is added only where a server is on another computer and nothing else speaks about encryption.

---

### AC-007: Tenants and plugins pass the shared tests

**Given** the shared tests in `test_tenants_and_plugins.py`, apart from the three that need records: `test_records_can_only_be_used_while_their_store_is_open`, `test_two_programs_see_the_same` and `test_a_tenant_never_sees_the_records_of_another`
**When** they run on Postgres
**Then** they pass.

---

### AC-008: Look-alike tenants don't both get in

**Given** two programs that add the tenants "Acme" and "acme" at the same moment, while a third is in the middle of a write to another tenant
**When** both are done
**Then** one of the two is refused, and neither waited for the third.

---

### AC-009: A search is fast enough

**Given** the records and searches that the design lists under "How far that goes"
**When** they run on GitHub's runner
**Then** the median of the 40 nearest is at most one second, with and without the filter
**And** all the numbers are in `design.md`
**And** if it takes longer after the design's two steps, the build stops until Devon has decided.

---

### AC-010: A missing test database is never overlooked

**Given** no Postgres for the tests
**When** the tests run
**Then** those that need it fail with one line that says how to start one, and none is skipped.
