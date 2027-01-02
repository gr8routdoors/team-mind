# ADR-013: One Postgres Database

**Status:** Proposed
**Date:** 2027-01-02
**Spec:** SPEC-014 (Postgres Store)
**Replaces, once accepted:** [ADR-010: Tenant Sharding](ADR-010-tenant-sharding.md)
**See also:** [ADR-012: Storage Interface](ADR-012-storage-interface.md), [ADR-008: Multi-Tenancy & Metadata Search](ADR-008-multi-tenancy-metadata-search.md)

## Context

Team Mind keeps each tenant's records in a SQLite file of its own. Search by words and by sound come next, and then a review queue and a curator that work beside the server. One database that holds the records, the vectors and the keyword index, and that several programs can use at once, makes each of these simpler. Devon chose Postgres for it in December 2026, and only Postgres for now. MongoDB may follow.

ADR-010 split the tenants into files because of how SQLite's vector extension searches: it takes the nearest records of everyone first, and filters by tenant afterwards. Other tenants' records then crowd out the ones that are wanted. Postgres can look at one tenant's records to begin with, so the reason for the split is gone.

Nobody has installed Team Mind yet, so nothing has to be moved.

## Decision

1. **Postgres 16 or later, with pgvector 0.8 or later,** is the only store. SQLite goes completely.
2. **Tenants share the tables.** Every row about a record names its tenant, and links between rows include it. So the database itself refuses a link between two tenants.
3. **A search compares every record of the tenant that passes the filters.** There is no approximate index at first. So filters and hidden records never leave a search short, and other tenants don't matter. The build measures the speed before it relies on this, and Devon decides if it isn't enough. An index can be added later without a change for callers or to the data.
4. **Writes to one tenant take turns,** and each happens completely or not at all. Reading never waits. If the connection breaks at the last moment of a write, nobody can say whether it was stored. That is an error, and Team Mind doesn't try again by itself.
5. **Metadata is kept twice:** once exactly as it came, and once as short values that filters look at.
6. **Three rules hold in every store.** A record has at most 10 MB of metadata. NaN and infinity, for which JSON has no form, are refused. A score counts as nothing once a record is older than 100 of its half-lives.
7. **A person names the database by its address,** with `--database` or `TEAM_MIND_DATABASE_URL`. The password goes into Postgres's own password file, into that variable or into `PGPASSWORD`, never into the option. Team Mind never stores or shows it.
8. **`docker compose up -d` starts a database for one person's computer,** which only that computer can reach. Without an address, Team Mind uses that one.

## Alternatives

- **A database, schema or partition for each tenant.** Every change to the tables would run once for each tenant, and adding one would need more rights. Nothing in return is needed today.
- **Postgres's row-level security.** It doesn't hold for administrators of the database server, and the local user is one. It fits once tenants have users of their own (Phase 4).
- **An approximate index (HNSW) from the start.** It finds most of the nearest vectors without looking at all of them, and filters afterwards. pgvector goes on looking when too few are left, but stops after 20,000 rows unless told otherwise. So a search could still come up short, and needs the comparison behind it anyway. Tenants would also share one index. It is one of the choices that Devon has if the measured speed isn't enough.
- **Keeping SQLite for small use.** Two databases would each have their own keyword and sound search, which are to behave the same.
- **Shipping Postgres with Team Mind.** Team Mind would have to build pgvector for every system, and to start, stop and upgrade a server.

## Consequences

- A person needs a Postgres, and usually Docker. That is one more step before the first search.
- One server holds everything, so it is saved, backed up and moved as one.
- A single tenant can't be moved as a file anymore. Its rows have to be copied.
- Anyone with the database's password can read and change every tenant.
- A search takes longer the more records its tenant has.
- Two writes to one tenant never overlap, also from two programs. A very busy tenant would notice that first.
- Metadata that holds NaN, infinity or more than 10 MB was stored before, and is now refused.
