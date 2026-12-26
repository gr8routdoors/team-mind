# Product Roadmap

**Build order from here:** (1) [Fix Outstanding Issues](#1-fix-outstanding-issues), (2) [Python Quality Tooling](#2-python-quality-tooling), (3) [Review Queue](#3-review-queue), (4) [Curator](#4-curator). Details are under Phase 3.

**How the work is done:** a pull request either changes behavior or restructures code, never both. Each one is small enough to undo by itself, and `main` keeps working throughout. The tests run on every pull request from the first step on.

**How to read the statuses:** on 2026-12-26 every item marked complete was checked against the running server. **WORKS** means it does what the item says from end to end. **PARTLY WORKING** means it shipped, but part of what the item says does not happen yet; the note names the gap and the step of Fix Outstanding Issues that closes it. An item that works can still have a smaller *Still to do*. From here on, an item moves to WORKS only when a test that drives the real server or command line proves it.

## Phase 1: Core Information Architecture — SHIPPED, FIXES OUTSTANDING

- **Central Knowledge Gateway:** MCP server with plugin registration and tool routing. *(SPEC-001 — WORKS)*
- **Bundle Ingestion Pipeline:** Two-phase pipeline — processors write, observers react. *(SPEC-001, SPEC-003 — PARTLY WORKING)*
  - *Gap:* local markdown and text files work. Web addresses and unsupported file types are dropped while the caller is told they were queued, and one bad item can stop the rest. *(Fix steps 3 and 4)*
- **Embedded Storage Engine:** SQLite with `sqlite-vec` and JSON1, plugin-scoped record types, indexed columns. *(SPEC-001, SPEC-002 — PARTLY WORKING)*
  - *Gap:* data is saved and survives restarts. The database file name you choose is ignored (only its folder counts), and text stored in Team Mind comes back as its chunks, not as the original. *(Fix steps 3 and 4)*
- **Trivial Plugin Proof-of-Concept:** Markdown semantic processor with chunking, embedding, and search. *(SPEC-001 — PARTLY WORKING)*
  - *Gap:* chunking and storage work. The embedding is a placeholder hash, so search finds matching text and not matching meaning. *(Fix step 5)*
- **Plugin Data Contracts:** Record type system with schemas, discovery tool, cross-plugin queries. *(SPEC-002 — WORKS)*
- **Plugin Developer Guide:** Documentation for building plugins — interfaces, storage modes, record types. *(SPEC-002, SPEC-003 — WORKS)*
  - *Still to do:* it does not say that search is a placeholder, and it says a record with no address leaves the others unharmed, which is not true yet. *(Fix steps 3 and 9)*

## Phase 2: Intelligence & Weighting — SHIPPED, FIXES OUTSTANDING

- **Usage-Based Ranking:** Cumulative moving average scoring with magnitude signals (-5 to +5). *(SPEC-004 — PARTLY WORKING)*
  - *Gap:* scores average correctly but only reorder results that the vector search already picked, so a highly rated document can still be missing. *(Fix step 7)*
- **Information Decay:** Plugin-declared decay half-life on record types, computed at query time. *(SPEC-004 — WORKS)*
  - *Still to do:* since SPEC-012 a declared half-life reaches new records, though nothing that ships declares one yet. Records updated in place keep the half-life they were first stored with. *(Fix step 7)*
- **Document Lifecycle:** In-place updates (`update_payload`) and wipe-and-replace (`delete_by_uri`). *(SPEC-004 — WORKS, with one loss: re-ingesting an edited file resets its feedback and shows hidden text again; see Fix step 7)*
- **Tombstoning:** Flag bad documents out of results without deletion, reversible. *(SPEC-004 — PARTLY WORKING)*
  - *Gap:* hiding works and can be undone, but hiding the top results can leave a search empty while other matches are still live. *(Fix step 7)*
- **Idempotent Ingestion:** Content hashing, plugin versioning, and IngestionContext for smart re-ingestion decisions. *(SPEC-005 — WORKS)*
- **Plugin Lifecycle Management:** Dynamic registration/unregistration at runtime, filtered event subscriptions (topic-based + fire hose), persistent plugin state. *(SPEC-006 — PARTLY WORKING)*
  - *Gap:* plugins load, unload and survive restarts. An event filter written into a plugin works, but one given at registration is ignored. Plugins added at runtime cannot search storage, and the command line does not load them. *(Fix steps 3 and 8)*
- **Semantic Type Routing:** Three-type model (semantic type, media type, record type), registration-time routing, available vs enabled activation model. *(SPEC-008 — PARTLY WORKING)*
  - *Gap:* routing works. The media type override is ignored, and a plugin's types cannot be changed without removing it. *(Fix step 8)*
- **Record Type Rename:** Renamed `doctype` → `record_type` throughout codebase — column, indexes, APIs, tests, and docs. *(SPEC-009 — WORKS)*

## Phase 3: Reliability & Extensibility — IN PROGRESS

### Delivered

- **Reliability Seeding:** Three-layer initial quality scoring — ingest hint (from caller), plugin-declared default on `RecordTypeSpec`, platform default (0.0). Seeds `usage_score` at ingestion time so high-quality sources rank higher immediately. Replaces the original inline Librarian concept (ADR-006). *(SPEC-007 — PARTLY WORKING)*
  - *Gap:* starting scores are saved, but their range is not checked and the first feedback replaces them. *(Fix step 7)*
- **Multi-Tenancy & Metadata Search:** Per-tenant SQLite file sharding via `TenantStorageManager`. Each tenant gets its own `data.sqlite` shard — KNN operates on exactly the right dataset by construction. Scatter-gather cross-tenant queries. Metadata search via `json_extract` equality filters on the existing `metadata` column. Optional vector query (weight-ranked retrieval when query is omitted). Plugin developer guide updated: plugins are tenant-unaware, use `bundle.storage`. *(SPEC-010 — PARTLY WORKING)*
  - *Gap:* each tenant has its own file and metadata filters work. Data can be written to any tenant, but no tool can search or read any but the default one, and the cross-tenant query is not connected to a tool. *(Fix step 6)*
- **Document Segments:** Formal parent-child hierarchy on the `documents` table via `parent_id` column. Parents are metadata containers (no vector, no weight). Segments are searchable, ratable children. Aggregate parent scoring computed at query time (AVG of children). Cascade delete for parents, surgical `delete_by_id` for segments. URI convention for segment naming. Segment ordering guaranteed by insertion order (`ORDER BY id`). MarkdownPlugin migrated to parent-child model. *(SPEC-011 — PARTLY WORKING)*
  - *Gap:* parents and segments are stored correctly. The full-text tool returns segments and a combined score for text sent in, but no tool does so for a file, and parents can appear in weight-ranked results. *(Fix steps 7 and 8)*
- **Structured Ingestion Contracts:** A validated write path that lets external providers — AI agents or deterministic tools — push **pre-refined records** into the catalog, validated against a JSON Schema at the boundary. Shipped as `submit_structured` (batch) plus a canonical `write_record` toolkit that is the **single validation choke point** (framework and plugins both write through it; every record write is schema-validated). **First schema enforcement** — `RecordTypeSpec.schema` is now mandatory and enforced, not advisory. Clarified the three-type model (`media_type` / `semantic_type` / `record_type`); `metadata` stored 1:1 with the payload for MongoDB portability. IDL is JSON Schema (Protobuf/Pydantic rejected). Raw-content-by-value folded in; framework-owned decoding rejected. Foundational primitive for Meta-Plugins and agent-populated plugins. *(SPEC-012 — WORKS; see ADR-011)*
  - *Still to do:* a record pushed under a `file:` or `http(s):` address cannot be read back, two records that share an address come back as one, and one record with no address, or one inline document with no media type, rejects the whole call. *(Fix steps 3 and 4)*

### 1. Fix Outstanding Issues

*(IN PROGRESS)* Make everything already on this roadmap do what it says, before anything is built on top. The usual gap is the last step: a piece was built and tested on its own, but the running server never uses it, or it accepts a setting and ignores it.

**Order:** the safety net (step 1), then the two file access gaps (step 2), then the rest, one gap per pull request. Every known gap starts as a test that is expected to fail, and its fix turns that test into a pass.

1. **Build the safety net.** Run the existing tests on every pull request with GitHub Actions. Then add tests that start the real server and command line in a temporary folder and use them the way a person would, with the known gaps listed as expected failures. Replace the weak tests that would pass on broken behavior. Two quick ones belong here, each as its own pull request: cap the `mcp` library below version 2 (a fresh install can break today), and delete the unused plugin table code in `storage.py`.
   - *Done when:* the tests run on every pull request, every shipped roadmap item has at least one test that drives the real server or command line, and no test touches real data in `~/.team-mind`.
2. **Close the two file access gaps.** Validate tenant names before they become folder names, and limit `get_full_document` to items that were ingested *(assumed; the specs don't say)*.
   - *Done when:* an unsafe tenant name is refused, and a file that was never ingested can't be read.
3. **Make ingestion honest and dependable.** Report what was saved, skipped and failed. Handle spaces and accents in paths, keep the good items when one fails, still notify observers about them, and never lose the old version when a re-ingest fails. Pick one rule for reporting errors and follow it everywhere. Make the command line options work, and have the command line load added plugins.
   - *Done when:* every item in a mixed batch gets its own true result.
4. **Finish both storage modes.** Ingest web pages (data held elsewhere), and return stored text and records whole from Team Mind's own copy (data held in Team Mind), whatever their address and even when several records share it.
   - *Done when:* a local file, a web page, sent text and a structured record can each be ingested, found and read back whole.
5. **Put in real embeddings.** Replace the placeholder, which ingest and search already share, with a real model. Its own pull request.
   - ***Planned choice:* the local model `all-mpnet-base-v2`,** which the [tech stack](../standards/project/tech-stack.md) already names. Text stays on the machine and it fits the 768-number vectors already stored. The cost is a larger install. A hosted model would be lighter to install, but it sends text out and charges for use.
   - *Done when:* a small set of reworded questions finds the right document in the top 3, and existing content can be re-embedded.
6. **Reach every tenant.** Let search, retrieval and full text take a tenant, as feedback already does, and connect the search across all of them, used when no tenant is named.
   - *Done when:* content saved to one tenant can be found and rated there, each result names its tenant, and an unknown option gives an error.
7. **Fix ranking.** Always fill the results, count starting scores alongside feedback, refresh a declared decay when a record is updated, check the range of reliability hints, leave parents out, and keep feedback and hidden status when a file is edited.
   - *Done when:* hiding the top 5 results brings up the next 5, and an edited file keeps its score and stays hidden.
8. **Finish plugins and segments.** Make event filters and media types given at registration work, give added plugins working storage access, and never leave a plugin half registered. Return a file's segments and combined score.
   - *Done when:* the plugin guide's own examples run as tests.
9. **Make the records true.** Correct the README, plugin guide, system overview and spec statuses, keep the reason given with feedback, make the retrieval tool's stated default match what it returns, and clear the known follow-ups in SPEC-012.
   - *Done when:* nothing is marked complete without a test from step 1.

*Not in this milestone:* searching tenants in parallel, permissions between tenants (Phase 4), permanent deletion (Reaper), and finding duplicates and conflicts (Curator).

### 2. Python Quality Tooling

*(PLANNED)* Port the quality setup from the ideator repo, and use it to leave a clear, well-written codebase, not only one that passes the checks. Nothing here changes behavior: the order is formatting, then types, then the storage split. Starts after the fixes merge, because both touch the same files and a format sweep would conflict with every open branch.

**Decided:** 88-character lines, strict types in tests as well as source, and splitting `storage.py` as part of this milestone, since the Review Queue will write through it.

**Starting point** (`main` at 30c911f, 17 source and 60 test files): Ruff reports 104 findings in source and 253 in tests, and Pyright strict reports 484 and 3,472. One function is over the complexity limit.

1. **Set up and sweep:** add the Ruff and Pyright strict configuration (Python 3.11, tool versions in the `uv` lock file), remove committed junk and unused code, and let Ruff fix and format everything.
2. **Shared test setup:** add common fixtures, then drop duplicate and empty tests. This comes before typing because it removes much of the typing work.
3. **Types:** source first, then tests.
4. **Storage split:** keep one `StorageAdapter` for the rest of Team Mind to call, with four parts behind it: setup, writes, search and scoring. Each insert, delete, filter and ranking formula is written once, and there is a public way to get one record. The Review Queue then gets its own file and saves through the same write path.
5. **Other structure:** move the plugin contracts out of `server.py`, simplify `process_bundle`, and stop modules reaching into each other's private parts.
6. **Words:** names, comments and the living docs.
7. **Turn on the strict checks:** add Ruff, the format check and Pyright strict to the tests that already run on every pull request, on Python 3.11 and 3.13.

- *Done when:*
  - Ruff, formatting and Pyright strict report zero for source and tests, with no ignore list.
  - A pull request fails its checks on any of them, or on a failing test.
  - No function is over 15 in complexity or branches, and no test reaches into a private connection.
  - `storage.py` is split into its four parts, and the tests that covered storage before still pass.
  - Every example in the plugin guide passes the same checks.

### 3. Review Queue

*(PLANNED)* Let people approve changes to what Team Mind knows before they take effect. It works through the MCP server, so any MCP client can be the review screen, and it supports both storage modes. Built before the Curator so that the Curator, plugins and agents all have one place to send proposals.

*The detail below is **PROPOSED**, to be confirmed when the spec is shaped:*

- **One proposals table**, with MCP tools to **add, list, open and resolve**. A proposal adds, changes or withdraws something, and holds its reason, its source and the version it was based on.
- **Data stored in Team Mind:** the draft lives in the queue, outside search. Approval writes it through `write_record`, so it is validated like any other record.
- **Data held elsewhere:** the plugin that owns the data stages the change at its source. After approval, Team Mind re-ingests it.
- **Safety:** if the record changed since the proposal was made, it is shown again before it can be approved. The old version is kept for undo. Approval is always a person's.
- **Order:** the stored half first, then the external half. A full web interface comes later, after the Curator.

### 4. Curator

- **Curator (the *marker* — a host for pluggable curation strategies):** Async, LLM-based background process that keeps the catalog coherent by running **curation strategies**. Out of the box it ships two — **semantic deduplication** (same fact across different URIs) and **conflict detection** (contradicting facts) — both styles of curation that keep the catalog free of redundancy and contradiction. Each strategy either **tombstones (reversible)** or **marks the item for human consideration**. This is the surviving form of the mission's "validation gate" differentiator (the inline Librarian was retired in ADR-006 in favor of background curation). **Its autonomous action is tombstone only — it never hard-deletes.** **Pluggable from day one:** the Curator is architected as a *host* for curation strategies from the start, not a fixed process that's generalized later — dedup and conflict detection are simply the first two strategies shipped on that architecture. A **`CurationStrategy` interface** (alongside `IngestProcessor` / `IngestObserver`) is part of the initial design, so teams can add their own strategies and **governance/compliance policies** (freshness, regulatory, domain- or org-specific rules) without touching core. **Independent by design (ADR-006), with two things to have first:** real embeddings (Fix step 5), because spotting duplicates and conflicts needs search by meaning, and the Review Queue above, where items it marks for human consideration wait. Service Profile provides/consumes edge-reconciliation is one such strategy, not a dependency. Capstone item, several iterations to dial in.
  - *Direction (to settle at spec time):* Runs as its **own independent process on its own cadence** (sweep-based), **fully decoupled from ingestion — no ingestion-path trigger, so ingestion never slows.** **Action configurable per information type/level** — autonomous **tombstone** vs. **mark for consideration**; high-reliability/"golden" docs protected; confidence-tiered. **v1 exploits reversible tombstone:** auto-tombstone a few safe info types → an instantly working system, with the audit report + restore below as the safety net. **Higher-stakes types go to the Review Queue as proposals.** It is built first, so this no longer waits for a v2. Paired with **Curation Audit & Review** (below).
  *(Future — see ADR-006)*

### Later in this phase

- **Reaper (tombstone retention / compaction — the *collector*):** Deterministic, **no-LLM** system-hygiene process that **permanently deletes items tombstoned longer than a configurable retention threshold** (per info type / tenant, incl. "never"), bounding datastore growth. **This is the only place hard delete happens, and it is safe by construction** — every deletion had a reversibility window first. Proven production pattern (Kafka tombstone retention / log compaction, soft-delete GC). **The retention threshold *is* the restore window:** a tombstoned item is recoverable until the Reaper collects it. Small, independent, deterministic — depends on nothing (tombstone already exists; likely needs a `tombstoned_at` timestamp on `doc_weights`) and is not in the build order above; it could be **pulled forward cheaply, ahead of the Curator.** Drains the tombstone queue the Curator fills. *(Future)*
- **Curation Audit & Review:** Visibility surface for automated/agent-driven curation: an **audit report of what's been tombstoned** with one-click **restore** (un-tombstone is already reversible) — surfacing each item's **scheduled reap date** so humans can restore before the Reaper permanently removes it — plus a **notification/subscription layer** so external systems (Slack/Teams/email/webhooks) can subscribe to curation events (an outward-facing event stream, distinct from the internal `IngestObserver`). Its review queue half is now its own item, built before the Curator ([Review Queue](#3-review-queue)). **Generalized beyond the Curator:** Service Profile agent inferences and any future auto-curation feed the same report and notifications. Sequenced alongside the Curator. *(Future)*
- **Web Review Interface:** A full web interface for the Review Queue, and for the audit report's restore, so reviewing doesn't need an MCP client. Comes after the Curator, once the queue has been used through MCP and the Curator is filling it. Related: Frontend UI (Phase 4). *(Future)*
- **Meta-Plugins / Chained Processing:** Observer-triggered secondary ingestion enabling complex processing pipelines (e.g., dependency audit across code + POM output). Builds on Structured Ingestion Contracts as its submission mechanism. First concrete driver: agent synthesis of Service Profiles (Phase 4). *(Future — see ADR-007)*

## Phase 4: Scale & Integrations

- **Service Profile Plugin(s):** A machine-readable service catalog living inside Team Mind — per service: dependencies (internal + external), schemas/data shapes, **provides/consumes** integration contracts, and persisted data. Hybrid population: deterministic extractors (POM/`package.json`/OpenAPI/`.proto`/migrations) self-extract ground-truth facts; an AI agent supplies **inferred** facts (real consumers, intent) via Structured Ingestion Contracts. Stored as parent (service) + segments (facets) with reliability tiering — deterministic facts high/no-decay, inferred facts lower/decaying. Starts as a single plugin with snap-in per-language extractors; graduates to a per-language plugin family. **Depends on SPEC-012; drives Meta-Plugins (agent synthesis); provides the Curator a curation strategy (provides/consumes edge reconciliation) — not a dependency in either direction.**
- **Database Migration:** Move from SQLite to self-hosted MongoDB (or similar) for robust vector and document storage at scale.
- **Access Control & RBAC:** Add security layers for different project access levels.
- **MS Teams Integration:** Bot for querying and contributing knowledge directly from chat.
- **Additional Tooling Integrations:** Other workspace and developer tool integrations as the platform matures.
- **Frontend UI:** Lightweight JavaScript UI for human browsing and management of the knowledge graph. Reviewing proposals is covered earlier, by the Web Review Interface (Phase 3).
