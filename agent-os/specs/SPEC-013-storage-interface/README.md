# SPEC-013: Storage Interface

> **Built.** Devon agreed to the design on January 1, 2027, with the choices under [Costly to change later](#costly-to-change-later).

## Background (for readers new to Team Mind)

Team Mind is an **MCP knowledge engine**. Plugins turn sources into **records**, which it stores, searches and ranks by how useful people found them. Each **tenant** has records of its own. A long source is stored as a **document** with a **segment** for each part. Full picture: `agent-os/context/architecture/system-overview.md`.

## Overview

Before this spec, everything that stored or found a record called `StorageAdapter`, one class of about 1,500 lines that was SQLite through and through. Plugins called it too. This spec put an interface in its place, which says what Team Mind asks of a store in Team Mind's own words. The SQLite code is now the first store behind it. Postgres comes next (roadmap section 3), and the interface is made so that MongoDB could follow without a change to it.

**Nothing that a person or an MCP client sees has changed:** the tools, their answers, the ids and the data files stayed as they were.

## Scope

**In scope:**

- The interface for one tenant's records, and the one for the store as a whole: its tenants, and the plugins that were added while it ran.
- The SQLite store behind it, split into setup, writes, search and scoring. Only that code knows SQLite.
- Moving every caller over: the pipeline, tools, command line and MarkdownPlugin.
- What plugins are given: the interface, in `bundle.records` and in their constructor.
- One set of storage tests that every store has to pass.

**Out of scope:**

- The Postgres store, and moving data to it (roadmap section 3).
- Search by words or by sound. Each joins the interface when it is built.
- A MongoDB store. It is checked on paper only, in `design.md`.
- Any new behavior. A bug found on the way gets a pull request of its own.

## Costly to change later

Each of these was cheap to choose before anything was built on it. Once two stores and other people's plugins depend on it, changing it means changing all of them.

| # | Choice | What it gives | What it costs |
|---|--------|---------------|---------------|
| 1 | **Whole steps in place of `transaction()`.** A plugin hands over a whole source, and the store replaces it in one go. | A plugin can't leave half a source behind, or hold up other programs. Each store does the step in its own way. | A plugin can't combine calls of its own into one step. A new combination needs a new call in the interface. |
| 2 | **Every storage call is awaited** (`await`). | Once a database server is behind it, Team Mind goes on with other work while that answers. | Every plugin that uses storage is written that way. With SQLite it brings nothing yet. |
| 3 | **A search can filter on any field,** as before, without the record type naming its fields first. | Nothing to declare, and no index to rebuild when a field is added. | Only "is equal to", and only fields at the top level. "More than" or "between" would need fields that are named beforehand, in MongoDB at least. |
| 4 | **Team Mind ranks what a search by meaning finds.** The store only finds the nearest records. | One formula, the same in every store. It can change without touching a store. | A few times more records travel from the database than are shown. |
| 5 | **Record ids stay whole numbers,** and promise nothing about order. | Short ids, which AI clients copy without mistakes. Nothing changes for them. | A MongoDB store has to hand out numbers itself, from a counter. |
| 6 | **Storage is handed out one tenant at a time,** instead of naming the tenant in each call. | A plugin that stores sources gets the right tenant's records, and can't mix them up. | A search across tenants asks each one in turn. |
| 7 | **A record of up to 10 MB has to fit in every store.** | A store can be replaced without records that no longer fit, as long as they are within that. | SQLite takes larger ones. The Postgres step has to say what happens to them. |
| 8 | **A store may find a new record a moment late,** but never brings back one that is hidden or deleted. | MongoDB fits. SQLite and Postgres find it at once anyway. | A plugin that saves and then searches has to wait first, with a call for that. |

The reasons, and what was turned down, are in `design.md` and ADR-012.

## Context

**References:**

- `src/team_mind_mcp/storage/interface.py`, `records.py`: the interface, with what goes in and comes out.
- `src/team_mind_mcp/storage/sqlite/`: the SQLite store.
- `src/team_mind_mcp/toolkit.py`, `source_records.py`, `sent_texts.py`, `search.py`, `reindex.py`, `retrieval.py`, `feedback.py`, `lifecycle.py`: the callers.
- `tests/stores.py`, `tests/core/storage/`: the tests that every store has to pass.
- `agent-os/product/roadmap.md`, sections 2 and 3.
- ADR-003 (relevance weighting), ADR-004 (idempotent ingestion), ADR-009 (segments), ADR-010 (one file per tenant), ADR-011 (`write_record`).

**Standards:** `testing`, `code-style/python`.

## Stories

See `stories.yml`. Each was one or more pull requests, which restructured code without changing behavior.

| ID | Story | Status |
|----|-------|--------|
| STORY-001 | Split the SQLite code by what it does | passing |
| STORY-002 | Read and search through the interface | passing |
| STORY-003 | Rate and hide through the interface | passing |
| STORY-004 | Store a source with one call | passing |
| STORY-005 | Write through the interface | passing |
| STORY-006 | Tenants and added plugins through the interface | passing |
| STORY-007 | One set of storage tests for every store | passing |
