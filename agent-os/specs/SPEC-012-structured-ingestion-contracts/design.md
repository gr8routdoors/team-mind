# SPEC-012: Structured Ingestion Contracts — Design

> **Built.** The sections up to Compatibility describe the code as it is. The Execution Plan at the end is the original plan, kept as a record.

## Overview

Adds an external door for pushing a **pre-refined record** — a fully-formed instance of a declared `record_type` — directly into the catalog, validated against a schema at the boundary. The caller (an AI agent in its own harness, or a deterministic tool) has already done the refinement; the framework validates the payload, writes it, and emits an event so subscribed observers react. This is the platform's **first schema enforcement**: before it, `RecordTypeSpec.schema` was an advisory dict validated by nothing.

The scope is deliberately small because most of the machinery already existed: routing, storage, observer subscription-by-record_type, and reliability seeding were all in place. This spec adds a validated write endpoint on top of them.

## The three types (vocabulary — use precisely)

The framework already models three distinct types (SPEC-008 / ADR-007). They must not be conflated:

| Type | Meaning | Example | Role here |
|------|---------|---------|-----------|
| `media_type` | raw data format | `text/markdown`, `audio/wav` | relevant only to the raw-content story, not the push path |
| `semantic_type` | semantic identity of the *input* | `meeting`, `service_repo` | routes raw input to refining plugins; **not** used on the push path |
| `record_type` | the *refined output* record | `service_profile`, `meeting_metrics` | **the key for this spec** — the caller sends one directly |

One `semantic_type` can fan out to many `record_type`s (a `meeting` → `meeting_metrics` + `architecture_strawman`), but that fan-out is a *raw-ingestion* concern. On the **structured-push path the caller has already refined to one `record_type`**, so routing is by `record_type` — no input-semantic fan-out to resolve.

## Data Flow

```
caller → submit_structured(records=[{record_type, payload, uri, reliability_hint?}, ...], tenant_id?)
  → IngestionPlugin.call_tool
    → IngestionPipeline.ingest_structured
       for each record (independently — best-effort across the batch):
         1. spec = registry.get_submittable_spec(record_type)       # or per-record error
         2. ctx = build IngestionContext(uri, record_type)          # SPEC-005 idempotency (insert vs update)
         3. doc_id = toolkit.write_record(                          # VALIDATES then writes (single choke point)
               storage, record_type, payload, uri, tenant, spec=spec,
               reliability_hint=reliability_hint, context=ctx)
               #  -> validate_record(payload, spec.schema)  # ALWAYS; per-record REJECT on failure, nothing written
               #  -> embed (from embed_source) + content_hash + reliability ladder + idempotent save_payload
         4. collect IngestionEvent(record_type=..., doc_ids=[doc_id], semantic_types=[])   # pushed records carry no input semantic_type
       5. existing observer Phase 2 fires subscribers (EventFilter.record_types)  # a raising observer is logged
       → return per-record results (written doc_id | errors)
```

No new subscription mechanism, no plugin write-hook, **no separate validation step** — validation lives inside `write_record`. Rejection is **strict per record** (an invalid record returns structured errors and writes nothing) and **best-effort across the batch** (valid records still land, whether a sibling was malformed, invalid, or failed while being stored) — matching `ingest_documents`. `submit_structured` is a thin external caller of `write_record`; the pipeline logic above is nearly all of it.

## The canonical write path (plugin toolkit)

To prevent write-sprawl (the framework writing one way, plugins another), record writes go through **one** method in a plugin toolkit/SDK, used by the framework on this path and available to plugins on other paths (raw ingestion, future meta-plugins):

```python
# team_mind_mcp.toolkit
def write_record(
    storage, record_type: str, payload: dict, uri: str, tenant_id: str,
    *, spec: RecordTypeSpec, reliability_hint: float | None = None,
    context: IngestionContext | None = None, parent_id: int | None = None,
    semantic_type: str | None = None, media_type: str | None = None,
    plugin_version: str | None = None, vector: list[float] | None = None,
) -> int:
    """Canonical record write. Owns, in order:
       - VALIDATION: validate_record(payload, spec.schema) ALWAYS; REJECT on failure (nothing written).
                     The single validation choke point — every record type declares a schema.
       - embedding: derive text from spec.embed_source (if declared) and embed; else no vector.
                    A `vector` that the caller made from that text beforehand is stored instead.
       - content_hash over the payload
       - reliability seeding ladder: reliability_hint -> spec.default_reliability -> 0.0  (SPEC-007)
         (one outside 0.0 to 1.0 is refused and nothing is written)
       - idempotency: update the row with the same (uri, plugin, record_type), else insert.
         `context` only picks among matching rows. An update keeps doc_id, and the score, age and
         tombstone in the weight row.
       - store the payload 1:1 as the metadata sub-document: save_payload / update_payload
         with a vector, save_metadata_record / update_metadata without one
       - envelope fields: given ones are written; omitted ones get defaults on insert and
         are left unchanged on update
       - decay: spec.decay_half_life_days is copied to the weight row on insert and
         on update
    """
```

**Validation is universal, for free.** Because everything that ships writes through `write_record`, *every* record — pushed externally via `submit_structured` **or** written by a plugin refining raw input — is validated against its record type's published schema. Every record type has a schema, and the external endpoint needs no validation logic of its own. The one exception is a SPEC-011 parent, which has no weight row: the plugin validates its payload with `validate_record` and stores it with `save_parent`. The storage methods below `write_record` validate nothing, so a plugin that calls `save_payload` itself bypasses the check. Both the framework (push) and any plugin (raw/meta) call `write_record` — a single, evolvable, self-validating write contract.

**Enforcement is mandatory — no opt-out.** Every record type declares a JSON Schema and every `write_record` call validates against it. We are pre-release with no published plugins, so there is no legacy to grandfather; and MongoDB's `$jsonSchema` will enforce at the store anyway, so enforcing at the framework now avoids a jarring change for future adopters. Registration **rejects a record type whose schema is missing, empty, invalid, or not `"type": "object"` at its root** (a bare property map is legal JSON Schema that validates nothing). The existing MarkdownPlugin is brought into compliance as part of this spec (real schemas; `metadata` aligned to payload-only). `submittable` is a *separate* axis — it controls only external push exposure, not whether validation happens.

## Embedding on the push path

The record type declares an optional **embed source** — the field path(s) whose text is vectorized:

- `spec.embed_source` set → `write_record` embeds that text; the record is vector-searchable. On the push path the pipeline embeds it beforehand in a thread and passes the `vector`, so that the server can answer others meanwhile.
- `spec.embed_source` absent → no vector; the record is a metadata-only document, still findable via SPEC-010 metadata search.

This keeps the framework able to write directly (no plugin logic needed). Push→parent/segment fan-out is **out of scope for v1** — a pushed record is one stored record.

## API Contracts

### `submit_structured`

```jsonc
{
  "name": "submit_structured",
  "description": "Submit one or more pre-refined records for validated ingestion against their record types' JSON Schemas.",
  "inputSchema": {
    "type": "object",
    "properties": {
      "records": {
        "type": "array",
        "description": "Batch of records; each validated and written independently.",
        "items": {
          "type": "object",
          "properties": {
            "record_type":     { "type": "string", "description": "The refined record type (routing key)." },
            "payload":         { "type": "object", "description": "The record as JSON; validated against the record type's schema. Stored 1:1 as the metadata sub-document." },
            "uri":             { "type": "string", "description": "Identity key for idempotency / updates." },
            "reliability_hint":{ "type": "number", "minimum": 0.0, "maximum": 1.0, "description": "Optional confidence seed (0.0–1.0); top rung of SPEC-007 reliability seeding." }
          },
          "required": ["record_type", "payload", "uri"],
          "additionalProperties": false
        }
      },
      "tenant_id": { "type": "string", "description": "Tenant for the batch (default: 'default')." }
    },
    "required": ["records"]
  }
}
```

The schema above tells callers what to send. The gateway enforces it on the call as a whole, but leaves the items of `records` (and of `uris` and `documents` in `ingest_documents`) to be judged one by one, so a malformed item does not refuse its siblings. An option that the schema doesn't name, such as a misspelled one, is refused at both levels.

**Batch, matching `ingest_documents`.** Each record is validated and written independently; the response is a **per-record result** list (written `doc_id`, or the errors for a record that was not written). A single record is a one-element list.

Two batch semantics, decided and fixed (for ADR-011):

- **Best-effort across the batch — no all-or-nothing rollback.** Valid records persist even when siblings fail; a rejected record never unwrites an already-written one. (Strict *per record*, best-effort *across* the batch.)
- **An empty `records` list is an error** — at least one record is required, matching `ingest_documents`. Nothing is written.

### `RecordTypeSpec`

```python
@dataclass
class RecordTypeSpec:
    name: str
    description: str
    schema: dict = field(default_factory=dict)     # MANDATORY JSON Schema — enforced by write_record
    plugin: str = ""
    decay_half_life_days: float | None = None
    default_reliability: float | None = None        # existing — middle rung of the reliability ladder
    submittable: bool = False                        # NEW — exposed to external submit_structured push (does NOT gate validation)
    embed_source: list[str] | None = None            # NEW — field path(s) to vectorize; None = metadata-only
```

`schema` is a **mandatory** JSON Schema, enforced on **every** `write_record` call regardless of `submittable`. It describes the `metadata` sub-document (payload) only and must not declare envelope fields (`id`, `uri`, `plugin`, `record_type`, `parent_id`, `semantic_type`, `media_type`, `plugin_version`, `content_hash`, `vector`, `tenant`). A registration guard rejects a missing, invalid or non-object schema and a `default_reliability` outside 0.0 to 1.0 for every record type. For `submittable` ones it also rejects envelope fields among the schema's top-level properties. `submittable` controls only whether external callers may push this record type via `submit_structured`; internal-only record types are still validated on every plugin write.

### Validator

```python
def validate_record(payload: dict, schema: dict) -> list[str]:
    """Validate payload against a JSON Schema; return [] if valid, else structured error strings."""
```

A single function, called **inside `write_record`** — not a separate pipeline step and not a multi-dialect registry. (A `PayloadValidator` seam is unnecessary ceremony at this scope; JSON Schema is the IDL.)

## Raw content by-value (one story, folded in)

A small adjacent capability: let a caller supply text inline instead of a URL. `ingest_documents` takes a `documents` array beside `uris`, whose items may carry `{uri, content, media_type}`; when `content` is present the processor uses it directly (no fetch), else it fetches by reference as before. `media_type` is required when `content` is present. One `uri` with two different sources is rejected, and an item that no enabled processor accepts is reported as not stored. Each item is judged by itself, so a rejected one is named in the reply with the reason and does not stop the others. The caller may hold the only other copy, so the pipeline keeps inline text whole, under `_sent_text` in the metadata of the document that the processor stored, until a newer text or the source's own content takes its place, and `get_full_document` returns it from there. Everything downstream — decode, interpret, write — is unchanged and stays **in the plugin** (decoding uses standard Python libraries; there is no framework decoder). This is roughly a few lines threaded through the bundle, hence a story here rather than its own spec.

## Reliability seeding (SPEC-007 passthrough)

`reliability_hint` is the top of the existing three-layer ladder, resolved in `write_record`:

1. `reliability_hint` (caller) → 2. `spec.default_reliability` → 3. `0.0` (platform).

The resolved value is passed as `initial_score` on insert, seeding `doc_weights.usage_score`, which feeds ranking (`WEIGHT_INFLUENCE`). Effect: a high-confidence pushed fact ranks up immediately. No new machinery — a passthrough to SPEC-007.

## Storage & Serialization — `metadata` is 1:1 with the payload

- **Envelope fields** — `uri`, `id`, `record_type`, `plugin`, `content_hash`, `plugin_version`, `semantic_type`, `media_type`, `parent_id` (+ vector, weights) — live on the **containing record** (columns today, Mongo top-level fields later).
- **`metadata`** is the **sub-document**, stored **1:1 with the validated payload** (`json.dumps` into the `metadata` column; a nested sub-document in Mongo). One key can come on top of the payload: `_sent_text`, which the pipeline adds when a document's text was sent by value.

A record type's **JSON Schema describes exactly the `metadata` sub-document**. At Mongo scale it can be translated to a `$jsonSchema` validator (ADR-011 §1 lists what has to be translated). No storage-schema change; the only binary in the store remains the embedding vector.

## Field Naming & Namespacing

Two namespaces; the contract owns only the payload.

- **Envelope** (framework-owned): record-level fields above — not in the contract.
- **Payload** (contract-owned): JSON Schema properties = `metadata` keys, 1:1, `snake_case`.

Rules: (1) `snake_case` payload keys; (2) 1:1, no aliasing — a schema property *is* the stored key; (3) never flatten — keep payload nested under `metadata`. Rule 3 prevents envelope/`_id` collisions (`metadata.uri` ≠ envelope `uri`) and makes SQLite→Mongo a query remap (`json_extract(metadata,'$.k')` → `{"metadata.k": ...}`). **Consequence:** we store/query by name, so payload **renames are storage-breaking** (adds are safe). Mongo `_id` mapping is an envelope/migration decision, IDL-independent.

## Registration & routing

- A record type is **submittable** iff `RecordTypeSpec.submittable` is `True`. Its declaring plugin is the single **declarer**.
- `PluginRegistry.register` enforces **one submittable declarer per record_type** (raises `ValueError`; mirrors the tool-collision check).
- Non-submittable record types are unaffected and may still be produced by multiple plugins.
- `submit_structured` routes `record_type → its declarer's spec → validate → write`. Subscribers are notified by the existing observer layer (`EventFilter.record_types`).

## Data model changes

**None.** Uses the existing `documents.metadata` + vector + weight rows.

## Dependencies

`pyproject.toml` gains `jsonschema`, the first validation dependency. No build step, no codegen.

## Trade-offs & Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Scope = one spec (push + raw-content story) | multiple specs vs. one | Routing/storage/observers/seeding already exist; the milestone is a validated write endpoint plus a small raw-by-value story. Framework decoding → rejected. |
| JSON Schema IDL | Protobuf vs. Pydantic vs. JSON Schema | JSON-native end to end; rich constraints in one lib; translatable to Mongo's `$jsonSchema`. |
| Framework writes; plugins share the write method | plugin `process_structured` hook vs. framework write + toolkit | A pushed record is already refined; the framework writes it. One canonical `write_record` (framework + plugins) prevents write-sprawl. |
| Validation lives inside `write_record` | validate in the endpoint vs. in the write method | Single choke point → external push AND plugin writes both validated against the published schema for free; the endpoint carries no validation logic. |
| **Validation is mandatory — no opt-out** | opt-in per record type vs. mandatory | Pre-release, so no legacy to grandfather; Mongo `$jsonSchema` will enforce at the store anyway. Every record type must declare a schema; MarkdownPlugin is made compliant here. `submittable` no longer gates validation (external-exposure only). |
| Raw content by-value = one story here | separate SPEC-013 vs. a story in this spec | Inline text vs. a URL is a few lines on the existing raw path; it doesn't earn a spec. SPEC-013 retired. |
| Declarative `embed_source` | plugin embed hook vs. declared source | Lets the framework write directly; covers the common case; complex embedding is future. |
| Route by `record_type` | `semantic_type` vs. `record_type` | The caller sends the refined output; `semantic_type` fan-out is a raw-path concern. |
| `metadata` 1:1 with payload | spread vs. sub-document | Contract = payload = `metadata`; envelope on the record; clean Mongo shape. |
| `uri` required (identity) | optional/hash-derived vs. required | Reuses SPEC-005 idempotency; enables updates; motivating case has a natural identity. |
| Batch endpoint (per-record results) | single record vs. batch | `ingest_documents` already batches (array of `uris`), so `submit_structured` matches it. Strict per record, best-effort across the batch; a single record is a one-element list. |
| Best-effort batch, no rollback | all-or-nothing vs. per-record | A sibling's failure never unwrites a valid record — matches `ingest_documents`' best-effort nature and is more useful than failing a 500-record batch on one bad row. |
| Empty batch is an error | accept empty (no-op) vs. reject | At least one record required, mirroring `ingest_documents`. |
| No `semantic_types` param on the tool | keep vs. drop | Not routing here (routing is by `record_type`). Pushed events carry `semantic_types=[]` — a pushed record has no input `semantic_type`; observers filter these by `record_type`. (If a semantic label on pushed events is ever wanted, it's a `RecordTypeSpec`-shape change, out of scope here.) |
| Keep `reliability_hint` | drop vs. keep | Thin passthrough to SPEC-007; enables confidence-tiering the Service Profile needs. |
| Single submittable declarer per record_type | multi vs. single | Unambiguous schema/write owner; caught at registration. |

## Compatibility

- `ingest_documents(uris=[...])` keeps its contract (plus the folded-in inline-content story). A file listed twice is processed once, and an observer that raises is logged and no longer fails the call.
- `RecordTypeSpec` gains `submittable`/`embed_source`, and `schema` becomes mandatory-and-enforced. There is **no external legacy** (pre-release), so mandatory validation is not a breaking change for adopters.
- **MarkdownPlugin is migrated in-spec** to a compliant, enforced schema (`metadata` reduced to payload-only; envelope fields removed from `metadata`). This is the only existing plugin affected.
- No storage-schema migration; the raw/extract path is otherwise unchanged.

---

## Execution Plan

The original plan, kept as a record. See `stories.yml` for what was built.

### Task 1: Validator + mandatory schema declaration
- Add `jsonschema`; `validate_record`.
- `RecordTypeSpec`: `schema` mandatory + `submittable` + `embed_source`.
- Registration guard: reject a missing/empty schema **and** a schema that declares envelope fields; single submittable-declarer uniqueness.
- Registry: `get_submittable_spec(record_type)`.

### Task 2: Canonical write path (toolkit) — with built-in validation
- `toolkit.write_record(...)` — **validation first** (`validate_record` against the enforced schema; reject on failure), then embedding (from `embed_source`), content_hash, reliability ladder (SPEC-007), idempotency (SPEC-005), `save_payload`/`update_payload`.
- `validate_record(payload, schema)` via `jsonschema`.

### Task 3: `submit_structured` tool + pipeline entry
- `IngestionPipeline.ingest_structured(...)` (validate → context → write → emit event).
- `submit_structured` on `IngestionPlugin`; strict error surfacing.
- Confirm existing observer Phase 2 fires by `record_type`.

### Task 4: Discovery
- Surface submittable record types + their JSON Schema in `list_record_types`.

### Task 5: Reference submittable plugin (test/example)
- A minimal plugin declaring a submittable record type + JSON Schema, exercising `submit_structured` end-to-end (pass + reject), independent of the Service Profile work.

### Task 6: MarkdownPlugin compliance
- Give `markdown_source` / `markdown_chunk` real, enforced JSON Schemas; remove envelope fields (e.g. `plugin`) from `metadata`.
- Route its writes through `write_record` so they are validated like everything else; verify SPEC-011 parent/segment parity.

### Task 7: Raw content by-value (folded-in story)
- Extend the `ingest_documents` item shape to `{uri, content?, media_type?}`; use inline `content` when present (no fetch), require `media_type` with it, keep `uri` as identity.
- Thread inline content through the bundle so plugins receive it; decoding stays in-plugin.

### Task 8: Documentation
- Plugin developer guide (submittable record types, `write_record` toolkit, embed_source, metadata 1:1, field-naming, the three-type vocabulary).
- System overview + ingestion diagrams; fix `record_type`/`semantic_type` conflation.
- Author proposed **ADR-011** (structured ingestion contracts; JSON Schema IDL; framework write + toolkit; metadata 1:1; three-type clarification; batch semantics — best-effort across the batch, empty-batch rejected).
