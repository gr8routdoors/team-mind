# ADR-012: Storage Interface

**Status:** Accepted
**Date:** 2027-01-01
**Spec:** SPEC-013 (Storage Interface)
**See also:** [ADR-003: Relevance Weighting](ADR-003-relevance-weighting.md), [ADR-004: Idempotent Ingestion](ADR-004-idempotent-ingestion.md), [ADR-010: Tenant Sharding](ADR-010-tenant-sharding.md), [ADR-011: Structured Ingestion Contracts](ADR-011-structured-ingestion-contracts.md)

## Context

Team Mind's storage was one SQLite class. The pipeline, the tools, the command line and every plugin called it directly, and some of them knew that files lay behind it: they held transactions open, kept files from being closed, or paused so that other programs could write.

Postgres replaces SQLite in the next milestone. MongoDB may follow, and should then be a fairly light lift. Both are servers that are reached over a network. MongoDB also finds new records a moment late, and filters a search only on fields that its index names.

## Decision

Team Mind and its plugins store and find records through an interface in Team Mind's own terms. SQLite is the first store behind it. What is costly to change once two stores depend on it:

1. **Whole steps, no transactions.** Each call happens completely or not at all. One of them replaces a source with its segments, and hands on ratings and hidden marks. Nothing holds a lock between two calls. To notice what others stored meanwhile, a caller passes on the revision that it has seen.
2. **Every call is asynchronous.**
3. **Filters work on any top-level field,** for equality, without declaring fields.
4. **The store finds the nearest records, and Team Mind ranks them.** Closeness is the straight-line distance between vectors of length 1. Ranking by score alone is the store's, since only the store can sort everything.
5. **Ids are whole numbers without a promised order.** Where order matters, each call promises it as a result.
6. **One object for each tenant's records,** handed out by the store as a whole.
7. **Every store takes records of up to 10 MB,** and gives back exactly what was saved.

A store may find a new record a moment late, and then offers a way to wait. What was hidden, deleted or replaced never comes back.

One set of tests describes all of this, and every store has to pass it.

## Alternatives

`design.md` of SPEC-013 lists what was turned down, and why: transactions in the interface, a callback inside the step, blocking calls in threads, declared filter fields, ranking in each store, text ids, and the tenant as an argument.

## Consequences

**Positive**

- A new store is one package, and a line or two where the store is chosen and where its tests are listed. The shared tests say when it is done.
- A plugin that stores a source with segments needs a parser, and no longer a careful order of a dozen calls.
- The rules of SQLite's files stay in the SQLite store.

**Negative**

- Plugins had to be written anew: every call is awaited, and `transaction()` is gone. No published plugin existed yet.
- A combination of writes that nobody foresaw needs a new call in every store.
- A MongoDB store has to hand out numbers, keep a list of hashes to filter by, and check its hits against the records.
- A record over 10 MB that SQLite took may not fit in a later store.
