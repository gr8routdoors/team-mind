# SPEC-007: Reliability Seeding — Design

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

Three-layer reliability seeding ensures documents enter the knowledge base with appropriate initial quality scores. The ingest hint is always available to plugins, and a plugin decides which hint it passes on. `write_record` then takes that hint, or else the record type's default, or else 0.0.

## Components

| Component | Type | Change |
|-----------|------|--------|
| IngestionBundle | Data Model | **Extended** — `reliability_hint: float | None` field. |
| RecordTypeSpec | Data Model | **Extended** — `default_reliability: float | None` field. |
| StorageAdapter | Abstraction | **Extended** — `initial_score` parameter on `save_payload`. |
| IngestionPipeline | Event Loop | **Extended** — `reliability_hint` parameter on `ingest()`. |
| IngestionPlugin | Plugin | **Extended** — `reliability_hint` parameter on `ingest_documents` MCP tool. |
| MarkdownPlugin | Plugin | **Updated** — Passes the hint to `write_record`, which resolves the layers. |

## Data Flow

### Three-layer resolution

```
1. Caller triggers ingestion with reliability_hint=0.8
     (e.g., "this is from the architecture repo")

2. Pipeline attaches hint to IngestionBundle
     bundle.reliability_hint = 0.8

3. Plugin decides which hint to pass to write_record:
     # Strategy A: the caller's hint (what MarkdownPlugin does)
     hint = bundle.reliability_hint

     # Strategy B: the higher of the hint and its own default
     hint = max(bundle.reliability_hint or 0, spec.default_reliability or 0)

     # Strategy C: ignore the caller's hint, always use domain knowledge
     hint = 0.95  # "I know my data is highly reliable"

     write_record(..., spec=spec, reliability_hint=hint)

4. write_record resolves the final value and passes it to the storage as initial_score:
     hint, if there is one -> spec.default_reliability -> 0.0

5. StorageAdapter seeds usage_score to the initial_score value:
     INSERT INTO doc_weights (doc_id, usage_score, decay_half_life_days) VALUES (?, ?, ?)
     # signal_count starts at 0, because initial_score is not a "signal"

A record that is updated in place keeps its score, so a hint has no effect on it.
```

### Interaction with existing weighting

- `initial_score` sets the starting `usage_score`. It's not a signal — `signal_count` stays 0.
- Future feedback signals average normally from the seeded starting point.
- The first signal is added to the seed, and the moving average then applies as usual. After `n` signals the score is their average plus `initial_score / n`. The first sum is held within [-5, +5], so a first signal of +5 leaves nothing of the seed.
- So of two records with the same feedback, the one with the higher seed never ranks lower.
- Example: initial_score=0.8, then one +3 signal → `new_score = 0.8 + 3 = 3.8`.
- Example: initial_score=0.8, then 10 signals of +3 → score is 3.08. It converges toward 3.0, gradually overriding the seed.

### Range

A reliability is a number from 0.0 to 1.0, whether it is a hint or a record type's default. The MCP tools, the CLI and `write_record` refuse one outside that range, and nothing is written. A plugin that declares such a default is not registered.

## API Changes

### IngestionBundle

```python
@dataclass
class IngestionBundle:
    uris: List[str]
    events: List[IngestionEvent] = field(default_factory=list)
    contexts: Dict[str, IngestionContext] = field(default_factory=dict)
    semantic_types: list[str] = field(default_factory=list)
    reliability_hint: float | None = None
    # More fields: see IngestionBundle in plugins.py
```

### RecordTypeSpec

```python
@dataclass
class RecordTypeSpec:
    name: str
    description: str
    schema: dict = field(default_factory=dict)
    plugin: str = ""
    decay_half_life_days: float | None = None
    default_reliability: float | None = None
    submittable: bool = False
    embed_source: list[str] | None = None
```

### StorageAdapter.save_payload

```python
def save_payload(
    self, uri, metadata, vector, plugin, record_type,
    parent_id=None,
    decay_half_life_days=None,
    content_hash=None,
    plugin_version="0.0.0",
    semantic_type="",
    media_type="",
    initial_score: float = 0.0,
) -> int:
```

`save_metadata_record`, for records without a vector, takes `initial_score` too.

### IngestionPipeline.ingest

```python
async def ingest(
    self, uris, semantic_types=None, reliability_hint=None, tenant_id="default",
    contents=None, declared_media_types=None,
) -> IngestionBundle | None:
```

### ingest_documents MCP tool

```
ingest_documents(uris?, documents?, semantic_types?, reliability_hint?: float, tenant_id?)
```

A call needs at least one item in `uris` or `documents`.

### CLI

```
team-mind-mcp ingest [targets] --reliability 0.8
```

## Execution Plan

### Task 1: Bundle + RecordTypeSpec fields
- Add `reliability_hint` to IngestionBundle.
- Add `default_reliability` to RecordTypeSpec.
- *Stories:* STORY-001, STORY-002

### Task 2: save_payload initial_score
- Add `initial_score` parameter.
- Seed `usage_score` in doc_weights INSERT.
- *Stories:* STORY-003

### Task 3: Pipeline + MCP + CLI propagation
- Pipeline passes hint to bundle.
- MCP tool accepts hint.
- CLI accepts --reliability flag.
- *Stories:* STORY-004

### Task 4: MarkdownPlugin integration
- Pass the bundle's hint to `write_record`, which resolves it against the default.
- *Stories:* STORY-005

### Task 5: Documentation
- Plugin developer guide, roadmap, system overview.
- *Stories:* STORY-006
