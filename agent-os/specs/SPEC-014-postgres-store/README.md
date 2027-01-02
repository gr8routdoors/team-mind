# SPEC-014: Postgres Store

> **Proposed.** Nothing here is built. The build starts once Devon agrees to this spec. What is his to decide is under [For Devon to decide](#for-devon-to-decide).

## Background (for readers new to Team Mind)

Team Mind is an **MCP knowledge engine**. Plugins turn sources into **records**, which it stores, searches and ranks by how useful people found them. Each **tenant** has records of its own. A long source is stored as a **document** with a **segment** for each part. A search by meaning compares **vectors**, the 768 numbers that stand for what a text is about. Full picture: `agent-os/context/architecture/system-overview.md`.

## Overview

Today each tenant's records are in a SQLite file of their own. This spec puts one Postgres database in place of all those files, behind the storage interface of SPEC-013, and removes SQLite completely. The `pgvector` extension keeps and compares the vectors.

**For a person, two things change.** Team Mind needs a running Postgres, which `docker compose up -d` starts from a file in the repo. And `--db-path` becomes `--database`, an address in place of a folder. Searching, ingesting, rating and the MCP tools stay as they are.

Nobody has Team Mind installed yet, so no data is moved.

## Scope

**In scope:**

- A Postgres store that passes every shared storage test.
- How Team Mind is told which database to use, and what it says when it can't use it.
- A Postgres for a person's own computer, and one for the tests.
- Two rules that every store follows from now on: what a number in the metadata can be, and how large a record can be.
- Removing SQLite: its store, its tests, its dependency, and the upgrades of older files.
- The documents that describe any of this.

**Out of scope:**

- Search by words or by sound. That is the next milestone (roadmap section 4).
- A MongoDB store. Nothing here makes it harder: see [design.md](design.md#what-this-leaves-for-mongodb).
- An approximate index for vectors. The design says when one is worth adding.
- Moving data out of SQLite files.
- Permissions between tenants, and a database user for each of them (Phase 4).
- Connecting through PgBouncer in its transaction mode.
- Backups. The README names the command, and Team Mind runs none.

## Decisions

| Question | Decision | Instead of | Why | ADR |
|----------|----------|------------|-----|-----|
| How are tenants kept apart? | All tenants share the tables. Every row names its tenant, and the keys make a link between two tenants impossible. | A database, schema or partition for each tenant; row-level security | One set of tables to create and upgrade, however many tenants there are | ADR-013 |
| How are the nearest records found? | By comparing every record of the tenant that passes the filters | An approximate index (HNSW) | It misses nothing, never comes up short, and keeps tenants apart by itself. It is what SQLite does today. | ADR-013 |
| How does a person name the database? | `--database ADDRESS`, or the variable `TEAM_MIND_DATABASE_URL`. Without either, the local one from `compose.yaml`. | A settings file; separate options for host, port and name | It is the form of address that every Postgres tool takes | ADR-013 |
| Where is the password kept? | In Postgres's own password file, or in the variable. `--database` refuses one. | Storing it ourselves; the system's keychain | Other users of a computer can see a program's options. The password file exists for this. | ADR-013 |
| How does a person get a Postgres? | `docker compose up -d`, with a file in the repo. An installed or hosted Postgres works too. | Shipping Postgres inside Team Mind; keeping SQLite for small use | One way to support, and the same image that the tests use | ADR-013 |
| How do the tests get one? | The same image, as a service in GitHub's checks and under a second port locally. Each test has a database of its own. | Mocks; one database for all tests | A test sees a real Postgres, and no other test's data | none |
| What happens to a record over 10 MB? | It is refused, in every store, and the rest of the batch goes on | Taking as much as Postgres can hold | What one store takes, the next one takes too | ADR-013 |
| What about NaN and infinity in metadata? | They are refused, in every store | Storing them as null or as text | JSON has neither. Changing a value without saying so would break "what is saved comes back the same". | ADR-013 |
| Which versions? | Postgres 16 and later, pgvector 0.8 and later | Only the newest | Sound search needs Postgres 16, and a later vector index needs pgvector 0.8 | ADR-013 |
| Which driver? | `psycopg` 3 with its connection pool | `asyncpg`; SQLAlchemy | It reads addresses, password files and variables just as Postgres's own tools do | ADR-013 |

The reasons in full, and what else was turned down, are in [design.md](design.md).

## For Devon to decide

1. **Docker as the usual way to get a Postgres.** *Recommended.* Two commands, the same on every system. The cost: a person needs Docker or a program like it. Docker Desktop is free for personal use and for companies with fewer than 250 employees and less than $10 million in yearly revenue. A larger company needs a paid plan for it, or Postgres from elsewhere. Team Mind itself only needs an address, so this is cheap to change later: it is one file and a page of instructions.
2. **A known password on that local Postgres.** *Recommended.* It only answers programs on the same computer, and a person types nothing. The cost: on a computer that several people share, the others can read and change the knowledge base until a password is set, which takes one line. Changing this later is cheap as well.

## Costly to change later

| # | Choice | What it gives | What it costs |
|---|--------|---------------|---------------|
| 1 | **Tenants share tables.** | Adding a tenant is one row. Thousands of them cost nothing. | Moving one tenant to a server of its own means copying rows, not a file. |
| 2 | **A record holds at most 10 MB.** | Every later store can take every record. | Raising it is easy. Lowering it isn't, once larger records are stored. |
| 3 | **The metadata is stored twice:** once exactly as it came, once as short values to filter by. | It comes back the same to the last character, and filters stay quick. | A little more space, and one function that has to fill both. |
| 4 | **Writes to one tenant take turns.** | No two writes can get in each other's way, and no deadlocks. SQLite does the same today. | One tenant can't be written to by several programs at the same moment. Reading never waits. |

Adding an approximate index for vectors later isn't on this list. It changes no data and no caller.

## Context

**References:**

- `src/team_mind_mcp/storage/interface.py`, `records.py`, `errors.py`: what the store has to do.
- `src/team_mind_mcp/storage/sqlite/`: the store that it replaces. Its rules for sent texts, scores and revisions carry over.
- `src/team_mind_mcp/cli.py`: the one place that chooses the store.
- `tests/core/storage/`, `tests/stores.py`: the tests that every store has to pass.
- `agent-os/product/roadmap.md`, section 3, with the list of what "done" means.
- ADR-010 (one file per tenant), which ADR-013 replaces. ADR-012 (storage interface).
- PostgreSQL's documentation on [connection strings](https://www.postgresql.org/docs/current/libpq-connect.html), the [password file](https://www.postgresql.org/docs/current/libpq-pgpass.html) and [JSON types](https://www.postgresql.org/docs/current/datatype-json.html), [pgvector's README](https://github.com/pgvector/pgvector), and [psycopg's documentation](https://www.psycopg.org/psycopg3/docs/), all read on January 2, 2027.

**Standards:** `testing`, `code-style/python`, `project/tech-stack`, `project/build`.

**Visuals:** None.

## Stories

See [stories.yml](stories.yml), with the acceptance criteria in [acs/](acs/coverage-matrix.md).

| ID | Story | Status |
|----|-------|--------|
| STORY-001 | Refuse what not every store can keep | failing |
| STORY-002 | Open a Postgres database | failing |
| STORY-003 | Save, replace, read and delete records | failing |
| STORY-004 | Search, rate and look after the vectors | failing |
| STORY-005 | Run Team Mind on Postgres | failing |
| STORY-006 | Remove SQLite | failing |
| STORY-007 | Bring the documents up to date | failing |
