# Future Work

_Parking lot for ideas that are out of scope for current phases._

## Service Profile Plugin

A plugin that builds and serves a structured, machine-readable profile of a
service — effectively a service catalog / contract registry living inside Team
Mind. A profile captures:

- **Dependencies:** internal service dependencies and external dependencies
  (third-party APIs, infra, libraries).
- **Schemas / data shapes:** the data structures the service uses.
- **Integration contracts:** what the service **provides** vs **consumes**
  (its inbound/outbound contracts).
- **Persisted data:** what the service stores in its own datastore.

**Open architectural question — population strategy.** Some of this is amenable
to deterministic extraction (parsing POM/package.json/OpenAPI specs/DB
migrations, i.e. the ingestion-tooling pattern already in the codebase), but
much of it — intent, "what contract does this really provide," inferring
consumers — needs an AI agent to synthesize. Likely a **hybrid**: deterministic
extractors feed an agent that assembles the profile. This overlaps directly
with the Phase 3 Curator (agent-driven background work, ADR-006)
and Meta-Plugins / Chained Processing (ADR-007) — Service Profile may be the
concrete use case that motivates building those.

## Kubernetes / Horizontal Scale

Run Team Mind on a Kubernetes cluster to scale ingestion and serving of data
independently. The current per-tenant SQLite sharding model (SPEC-010) is
embedded and single-node, so a distributed runtime needs a store that is reached
over the network. The roadmap plans one, Postgres (Phase 3), and names MongoDB as
a possible second store (Phase 4).

## Confluence Integration

Ingest from and (optionally) render query results back out to Confluence — the
enterprise leans on it heavily. Not yet scoped. The architecture already
anticipates it: plugins are routed by semantic and
media type rather than by URI scheme, and ADR-002 names Confluence docs as a
target for the source-backed plugin storage mode. A Confluence ingestion plugin
would slot into the existing plugin model, though a scheme of its own, like
`confluence://`, would first have to be allowed: ingestion by reference takes
only `file`, `http` and `https` addresses today. Bidirectional (write-back) rendering
is a larger, separate capability.
