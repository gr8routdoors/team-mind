# Product Roadmap

**Build order from here:** (1) [finish the last fixes](#1-fix-outstanding-issues), (2) [Python Quality and Storage Interface](#2-python-quality-and-storage-interface), (3) [Postgres](#3-postgres), (4) [Keyword and Sound Search](#4-keyword-and-sound-search), (5) [Review Queue](#5-review-queue), (6) [Curator](#6-curator). Details are under Phase 3.

**The database:** Postgres is the one database for now, and it replaces SQLite. The storage layer is designed so that a store can be extended or swapped, with both Postgres and MongoDB in mind, so that adding MongoDB later is a fairly light job.

**How the work is done:** a pull request either changes behavior or restructures code, never both. Each one is small enough to undo by itself, and `main` keeps working throughout. The tests run on every pull request.

**How to read the statuses:** they were last checked on 2026-12-26 against `main` at 7403440, where the tests pass. **WORKS** means a test that drives the real server or command line proves the item. **PARTLY WORKING** means it shipped, but part of what it promises does not happen yet; the note names the gap. An item that works can still have a smaller *Still to do*.

## Phase 1: Core Information Architecture — SHIPPED

- **Central Knowledge Gateway:** MCP server with plugin registration and tool routing. *(SPEC-001 — WORKS)*
- **Bundle Ingestion Pipeline:** Two-phase pipeline — processors write, observers react. *(SPEC-001, SPEC-003 — WORKS)*
- **Embedded Storage Engine:** SQLite with `sqlite-vec` and JSON1, plugin-scoped record types, indexed columns. *(SPEC-001, SPEC-002 — WORKS; to be replaced by [Postgres](#3-postgres))*
- **Trivial Plugin Proof-of-Concept:** Markdown semantic processor with chunking, embedding, and search. Search goes by meaning, with a model that runs on the same computer. *(SPEC-001 — WORKS)*
  - *Still to do:* without the model, ingesting many files tries the download again for each one. The plugin reads Markdown and plain text from the web, not HTML pages.
- **Plugin Data Contracts:** Record type system with schemas, discovery tool, cross-plugin queries. *(SPEC-002 — WORKS)*
- **Plugin Developer Guide:** Documentation for building plugins — interfaces, storage modes, record types. *(SPEC-002, SPEC-003 — WORKS)*

## Phase 2: Intelligence & Weighting — SHIPPED, ONE GAP OPEN

- **Usage-Based Ranking:** Cumulative moving average scoring with magnitude signals (-5 to +5). Each signal is kept with its reason. *(SPEC-004 — WORKS)*
- **Information Decay:** Plugin-declared decay half-life on record types, computed at query time. *(SPEC-004 — WORKS)*
  - *Still to do:* nothing that ships declares a half-life yet, so only added plugins use it. A record updated in place keeps the half-life it was first stored with, even if its plugin has declared another since. *(Fix step 7)*
- **Document Lifecycle:** In-place updates (`update_payload`) and wipe-and-replace (`delete_by_uri`). *(SPEC-004 — WORKS)*
- **Tombstoning:** Flag bad documents out of results without deletion, reversible. *(SPEC-004 — WORKS)*
- **Idempotent Ingestion:** Content hashing, plugin versioning, and IngestionContext for smart re-ingestion decisions. *(SPEC-005 — PARTLY WORKING)*
  - *Gap:* ingesting an unchanged file again changes nothing, but a plugin has to work that out itself. The spec says that the context tells it whether the content changed (`content_changed`), and that is always empty. *(Fix step 9)*
- **Plugin Lifecycle Management:** Dynamic registration/unregistration at runtime, filtered event subscriptions (topic-based + fire hose), persistent plugin state. *(SPEC-006 — WORKS)*
  - *Still to do:* the built-in Markdown plugin is back with its original settings after a restart, even if it was removed or added again with others.
- **Semantic Type Routing:** Three-type model (semantic type, media type, record type), registration-time routing, available vs enabled activation model. *(SPEC-008 — WORKS)*
- **Record Type Rename:** Renamed `doctype` → `record_type` throughout codebase — column, indexes, APIs, tests, and docs. *(SPEC-009 — WORKS)*

## Phase 3: Reliability & Extensibility — IN PROGRESS

### Delivered

- **Reliability Seeding:** Three-layer initial quality scoring — ingest hint (from caller), plugin-declared default on `RecordTypeSpec`, platform default (0.0). Seeds `usage_score` at ingestion time so high-quality sources rank higher immediately. Replaces the original inline Librarian concept (ADR-006). *(SPEC-007 — WORKS)*
- **Multi-Tenancy & Metadata Search:** Per-tenant SQLite file sharding via `TenantStorageManager`. Each tenant gets its own `data.sqlite` shard — KNN operates on exactly the right dataset by construction. Scatter-gather cross-tenant queries. Metadata search via `json_extract` equality filters on the existing `metadata` column. Optional vector query (weight-ranked retrieval when query is omitted). Plugin developer guide updated: plugins are tenant-unaware, use `bundle.storage`. *(SPEC-010 — WORKS)*
- **Document Segments:** Formal parent-child hierarchy on the `documents` table via `parent_id` column. Parents are metadata containers (no vector, no weight). Segments are searchable, ratable children. Aggregate parent scoring computed at query time (AVG of children). Cascade delete for parents, surgical `delete_by_id` for segments. URI convention for segment naming. Segment ordering guaranteed by insertion order (`ORDER BY id`). MarkdownPlugin migrated to parent-child model. *(SPEC-011 — WORKS)*
  - *Still to do:* `delete_by_id` and `get_parent_aggregate_score` are built and tested, but nothing in Team Mind uses them. Decide whether they stay. (The combined score that people see comes from `get_document_segments`.)
- **Structured Ingestion Contracts:** A validated write path that lets external providers — AI agents or deterministic tools — push **pre-refined records** into the catalog, validated against a JSON Schema at the boundary. Shipped as `submit_structured` (batch) plus a canonical `write_record` toolkit that is the **single validation choke point** (framework and plugins both write through it; every record written through it is schema-validated). **First schema enforcement** — `RecordTypeSpec.schema` is now mandatory and enforced, not advisory. Clarified the three-type model (`media_type` / `semantic_type` / `record_type`); `metadata` stored 1:1 with the payload for MongoDB portability. IDL is JSON Schema (Protobuf/Pydantic rejected). Raw-content-by-value folded in; framework-owned decoding rejected. Foundational primitive for Meta-Plugins and agent-populated plugins. *(SPEC-012 — WORKS; see ADR-011)*

### 1. Fix Outstanding Issues

*(NEARLY DONE)* Make everything already on this roadmap do what it says, before anything is built on top. Pull requests 27 to 65 closed nearly all of the gaps that the audit found, and the tests that were expected to fail now pass. Steps 7 and 9 have something left. The smaller leftovers under Phases 1 to 3 can wait.

1. **Safety net. DONE.** The tests run on every pull request. They start the real server and command line, and leave `~/.team-mind` alone.
2. **File access gaps. DONE.** Unsafe tenant names are refused, and only what was ingested can be read.
3. **Honest and dependable ingestion. DONE.** Every item gets its own result, one bad item no longer stops the others, and the old version stays until the new one is stored.
4. **Both storage modes. DONE.** Local files, Markdown and plain text on the web, sent text and structured records can each be ingested, found and read back whole.
5. **Real embeddings. DONE.** Search goes by meaning with `all-mpnet-base-v2`, which runs on the same computer, so no text leaves it.
6. **Every tenant. DONE.** Content in any tenant can be found, read and rated, and a search with no tenant named covers all of them.
7. **Ranking. ONE PART OPEN.** Hidden results make room for the next ones, starting scores count alongside feedback, and an edited file keeps its ratings and hidden text.
   - *Still open:* refresh a declared half-life when a record is updated in place. ADR-003 and the plugin guide describe today's behavior, so the fix changes them too.
8. **Plugins and segments. DONE.** Event filters and media types given at registration work, a refused plugin leaves nothing behind, and the plugin guide's main examples run as tests.
9. **Records. OPEN.** The plugin guide, system overview and spec statuses now match the code. Still open:
   - 21 acceptance criteria describe older behavior. Changing them needs the owner's approval (guardrail GR-U02).
   - `content_changed` (SPEC-005): build it, or change its criteria. The README calls SPEC-005 complete until then.
   - The check that keeps Team Mind's own field names out of a pushed record's schema misses five of them (a follow-up listed in SPEC-012).
   - `mission.md` presents vetting against golden documents and spotting contradictions as features, and neither exists yet.
   - *Done when:* every item marked WORKS has a test from step 1, every story marked as passing names its proof, and `mission.md` says what is still planned.

*Not in this milestone:* searching tenants in parallel, permissions between tenants (Phase 4), permanent deletion (Reaper), and finding duplicates and conflicts (Curator).

### 2. Python Quality and Storage Interface

*(PLANNED)* Port the quality setup from the ideator repo, and use it to leave a clear, well-written codebase, not only one that passes the checks. Turn the storage code into an interface that the rest of Team Mind works through, so that Postgres can replace SQLite behind it. **Nothing here changes what a person or an MCP client sees,** and SQLite stays underneath until the next milestone. The calls that plugins make to storage do change, and no published plugin depends on them.

**Decided:** 88-character lines, strict types in tests as well as source, splitting `storage.py` in this milestone, and an interface designed with both Postgres and MongoDB in mind.

**Starting point:** `StorageAdapter` is one SQLite class in a file of 1,428 lines. `tenant_manager.py`, `cli.py` and about 30 test files also use SQLite or its connection directly. Before the fixes (`main` at 30c911f), Ruff reported 104 findings in source and 253 in tests, and Pyright strict reported 484 and 3,472. Both are counted again when this starts.

1. **Set up and sweep:** add the Ruff and Pyright strict configuration (Python 3.11, tool versions in the `uv` lock file), remove committed junk and unused code, and let Ruff fix and format everything.
2. **Shared test setup:** add common fixtures, then drop duplicate and empty tests. This comes before typing because it removes much of the typing work.
3. **Types:** source first, then tests.
4. **Storage interface:** describe what Team Mind asks of a store, covering the records and also the lists of tenants and plugins. The SQLite code becomes the first store behind it, split into setup, writes, search and scoring, and only that code knows about SQLite. Plugins are handed the interface too.
5. **Other structure:** move the plugin contracts out of `server.py`, simplify `process_bundle`, stop modules reaching into each other's private parts, and drop the `tenant_id` argument that `write_record` never uses.
6. **Words:** names (including the last uses of `doctype`), comments and the living docs.
7. **Turn on the strict checks:** add Ruff, the format check and Pyright strict to the tests that already run on every pull request, on Python 3.11 and 3.13.

*How the interface works is **PROPOSED**, to be confirmed when the spec is shaped:*

- **It speaks in Team Mind's terms,** for example: save a record, look up what is stored for a source, find by meaning, filter, rate, hide, delete. Search by words and by sound joins it when that is built. No SQL, connections, database rows or database errors come through it.
- **It offers whole steps instead of transactions.** A step happens completely or not at all. The main one replaces a source's document and segments, and carries over the ratings and hidden marks of the pieces that stayed. Plugins use it in place of today's `transaction()`.
- **It says when a saved record can be found.** In Postgres that is at once. MongoDB's text and vector search run in a separate program that catches up a moment later, also after a record is hidden or deleted. So the interface promises that hidden records never come back, and offers a way to wait until a saved one can be found.
- **One shared set of storage tests** that every store must pass. SQLite passes it first, then Postgres, and a later MongoDB store has a clear target.

*To settle in the spec, because each one is costly to change once two stores depend on it:*

- **Filters:** SQLite and Postgres can filter a search on any metadata field. MongoDB can only filter a vector search on fields named in its index beforehand, so record types may have to declare theirs.
- **Record ids and order:** ids are rising integers today, and segments and feedback are sorted by them. Both should work without that.
- **Tenants:** whether every call names its tenant, instead of opening one store per tenant.
- **Waiting on a server:** whether calls are asynchronous, since both later stores are reached over a network.
- **Size and closeness:** how large one record may be, and one scale for how close a match is, the same in every store.
- **Ranking:** whether the formula runs inside each store or once in Team Mind. Once is less work for each new store, and inside the store can be faster.

- *Done when:*
  - Ruff, formatting and Pyright strict report zero for source and tests, with no ignore list.
  - A pull request fails its checks on any of them, or on a failing test.
  - No function is over 15 in complexity or branches.
  - Only the SQLite store and its own tests run SQL or import `sqlite3`, apart from the few real-server tests that look inside the data files. The shared storage tests pass on it.
  - The tests that drive the real server and command line pass with the same expected results as before.
  - The plugin guide's examples that run as tests pass the same checks.

### 3. Postgres

*(PLANNED)* Write the Postgres store behind the interface and remove SQLite. One server then holds the records, the vectors and later the keyword search, and they are saved together.

**Decided:** Postgres is the only database for now, and MongoDB isn't built here. Nobody has Team Mind installed yet, so no data has to be moved.

*The detail below is **PROPOSED**, to be confirmed when the spec is shaped:*

- **Vectors** are stored and searched with the `pgvector` extension, which is installed separately from Postgres.
- **SQLite goes completely,** along with the code that upgrades older SQLite databases. The `reindex` command stays, for a change of search model.
- **To settle in the spec:**
  - How tenants are kept apart. Today each one has its own SQLite file (ADR-010).
  - How a person tells Team Mind which Postgres to use, how its password is kept, and what replaces `--db-path`.
  - How a person gets a Postgres on their own computer, since Team Mind needs no server today, and how the tests get one.
- **The documents change with it:** the tech stack, the system overview and the decision records that assume SQLite or MongoDB. Until then, this roadmap is the current decision.

- *Done when:*
  - The shared storage tests and the tests that drive the real server and command line pass on a real Postgres, on every pull request. Tests about SQLite files are replaced or removed, and the spec lists each one.
  - A search with filters or hidden records still fills its results, and one tenant's search never returns another's records.
  - No SQLite code or dependency is left.
  - A new user can get from nothing to a first search by following the README.

### 4. Keyword and Sound Search

*(PLANNED)* Search by meaning can miss an exact name, code or error message. Add search by words first, then search by sound for names that are spelled differently from how they were stored. Neither exists yet.

**Decided:** both come after Postgres, keyword search first.

*The detail below is **PROPOSED**, to be confirmed when the spec is shaped:*

- **Keyword search** uses the text search built into Postgres. One search can go by meaning, by words or by both, and gives one ranked list. Hidden records, ratings, filters and tenants count as they do today.
- **Sound search** uses the `fuzzystrmatch` extension that comes with Postgres. Its Soundex was made for English names and handles accented letters badly. Its Daitch-Mokotoff method (Postgres 16 or newer) does better with other names.
- **Both go through the storage interface** as "find by words" and "find by sound", each with its own shared storage tests. The interface promises "sounds alike", not one particular method.
- **To settle in the spec:** how codes, file names and error messages are split into words, whether finding part of a word is needed too, and which words are stored by sound.

- *Done when:* searching for an exact code finds the record that contains it even when search by meaning ranks others higher, and searching for "Smyth" finds "Smith".

### 5. Review Queue

*(PLANNED)* Let people approve changes to what Team Mind knows before they take effect. It works through the MCP server, so any MCP client can be the review screen, and it supports both storage modes. Built before the Curator so that the Curator, plugins and agents all have one place to send proposals.

*The detail below is **PROPOSED**, to be confirmed when the spec is shaped:*

- **One list of proposals**, kept through the storage interface, with MCP tools to **add, list, open and resolve**. A proposal adds, changes or withdraws something, and holds its reason, its source and the version it was based on.
- **Data stored in Team Mind:** the draft lives in the queue, outside search. Approval writes it through `write_record`, so it is validated like any other record.
- **Data held elsewhere:** the plugin that owns the data stages the change at its source. After approval, Team Mind re-ingests it.
- **Safety:** if the record changed since the proposal was made, it is shown again before it can be approved. The old version is kept for undo. Approval is always a person's.
- **Order:** the stored half first, then the external half. A full web interface comes later, after the Curator.

### 6. Curator

- **Curator (the *marker* — a host for pluggable curation strategies):** Async, LLM-based background process that keeps the catalog coherent by running **curation strategies**. Out of the box it ships two — **semantic deduplication** (same fact across different URIs) and **conflict detection** (contradicting facts) — both styles of curation that keep the catalog free of redundancy and contradiction. Each strategy either **tombstones (reversible)** or **marks the item for human consideration**. This is the surviving form of the mission's "validation gate" differentiator (the inline Librarian was retired in ADR-006 in favor of background curation). **Its autonomous action is tombstone only — it never hard-deletes.** **Pluggable from day one:** the Curator is architected as a *host* for curation strategies from the start, not a fixed process that's generalized later — dedup and conflict detection are simply the first two strategies shipped on that architecture. A **`CurationStrategy` interface** (alongside `IngestProcessor` / `IngestObserver`) is part of the initial design, so teams can add their own strategies and **governance/compliance policies** (freshness, regulatory, domain- or org-specific rules) without touching core. **Independent by design (ADR-006), with one thing to have first:** the Review Queue above, where items it marks for human consideration wait. Search by meaning, which spotting duplicates and conflicts needs, is already in place. Service Profile provides/consumes edge-reconciliation is one such strategy, not a dependency. Capstone item, several iterations to dial in.
  - *Direction (to settle at spec time):* Runs as its **own independent process on its own cadence** (sweep-based), **fully decoupled from ingestion — no ingestion-path trigger, so ingestion never slows.** **Action configurable per information type/level** — autonomous **tombstone** vs. **mark for consideration**; high-reliability/"golden" docs protected; confidence-tiered. **v1 exploits reversible tombstone:** auto-tombstone a few safe info types → an instantly working system, with the audit report + restore below as the safety net. **Higher-stakes types go to the Review Queue as proposals.** Paired with **Curation Audit & Review** (below).
  *(Future — see ADR-006)*

### Later in this phase

- **Reaper (tombstone retention / compaction — the *collector*):** Deterministic, **no-LLM** system-hygiene process that **permanently deletes items tombstoned longer than a configurable retention threshold** (per info type / tenant, incl. "never"), bounding datastore growth. **This is the only place hard delete happens, and it is safe by construction** — every deletion had a reversibility window first. Proven production pattern (Kafka tombstone retention / log compaction, soft-delete GC). **The retention threshold *is* the restore window:** a tombstoned item is recoverable until the Reaper collects it. Small, independent, deterministic — depends on nothing (tombstone already exists; likely needs a `tombstoned_at` timestamp on `doc_weights`) and is not in the build order above; it could be **pulled forward cheaply, ahead of the Curator.** Drains the tombstone queue the Curator fills. *(Future)*
- **Curation Audit & Review:** Visibility surface for automated/agent-driven curation: an **audit report of what's been tombstoned** with one-click **restore** (un-tombstone is already reversible) — surfacing each item's **scheduled reap date** so humans can restore before the Reaper permanently removes it — plus a **notification/subscription layer** so external systems (Slack/Teams/email/webhooks) can subscribe to curation events (an outward-facing event stream, distinct from the internal `IngestObserver`). Its review queue half is now its own item, built before the Curator ([Review Queue](#5-review-queue)). **Generalized beyond the Curator:** Service Profile agent inferences and any future auto-curation feed the same report and notifications. Sequenced alongside the Curator. *(Future)*
- **Web Review Interface:** A full web interface for the Review Queue, and for the audit report's restore, so reviewing doesn't need an MCP client. Comes after the Curator, once the queue has been used through MCP and the Curator is filling it. Related: Frontend UI (Phase 4). *(Future)*
- **Meta-Plugins / Chained Processing:** Observer-triggered secondary ingestion enabling complex processing pipelines (e.g., dependency audit across code + POM output). Builds on Structured Ingestion Contracts as its submission mechanism. First concrete driver: agent synthesis of Service Profiles (Phase 4). *(Future — see ADR-007)*

## Phase 4: Scale & Integrations

- **Service Profile Plugin(s):** A machine-readable service catalog living inside Team Mind — per service: dependencies (internal + external), schemas/data shapes, **provides/consumes** integration contracts, and persisted data. Hybrid population: deterministic extractors (POM/`package.json`/OpenAPI/`.proto`/migrations) self-extract ground-truth facts; an AI agent supplies **inferred** facts (real consumers, intent) via Structured Ingestion Contracts. Stored as parent (service) + segments (facets) with reliability tiering — deterministic facts high/no-decay, inferred facts lower/decaying. Starts as a single plugin with snap-in per-language extractors; graduates to a per-language plugin family. **Depends on SPEC-012; drives Meta-Plugins (agent synthesis); provides the Curator a curation strategy (provides/consumes edge reconciliation) — not a dependency in either direction.**
- **MongoDB as a second store (possible, not planned):** A MongoDB store behind the same storage interface, if the scale or a company's own setup ever calls for it. It has to pass the shared storage tests, and existing data would need a way to move.
- **Access Control & RBAC:** Add security layers for different project access levels.
- **MS Teams Integration:** Bot for querying and contributing knowledge directly from chat.
- **Additional Tooling Integrations:** Other workspace and developer tool integrations as the platform matures.
- **Frontend UI:** Lightweight JavaScript UI for human browsing and management of the knowledge graph. Reviewing proposals is covered earlier, by the Web Review Interface (Phase 3).
