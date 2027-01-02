# SPEC-004: Relevance Weighting System — Design

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

Platform-managed relevance weighting that combines usage feedback signals with time-based decay to rank retrieval results beyond pure vector similarity. The spike (STORY-001) validates the technical approach before production implementation.

## Components

| Component | Type | Change |
|-----------|------|--------|
| doc_weights table | Storage | **New** — Separate table for usage scores, signal counts, timestamps, tombstone flags. |
| feedback_log table | Storage | **New** — Every feedback call, with its reason. |
| RecordTypeSpec | Data Model | **Extended** — Optional `decay_half_life_days` field. |
| StorageAdapter | Abstraction | **Extended** — Weight row creation on save, composite scoring on retrieval. |
| FeedbackPlugin | Plugin | **New** — ToolProvider exposing the `provide_feedback` and `list_feedback` MCP tools. |
| PluginRegistry | Core Manager | **Unchanged** — FeedbackPlugin registers like any other ToolProvider. |

## Spike: STORY-001

The spike must answer three questions:

### Q1: Can sqlite-vec KNN compose with a scoring JOIN?

Test whether this query pattern works and performs:
```sql
SELECT d.id, d.uri, d.metadata, v.distance, w.usage_score,
       (v.distance - COALESCE(w.usage_score, 0) * 0.1) AS final_rank
FROM vec_documents v
JOIN documents d ON v.id = d.id
LEFT JOIN doc_weights w ON d.id = w.doc_id
WHERE v.embedding MATCH ? AND k = ?
ORDER BY final_rank
```

### Q2: What's the performance impact of the JOIN?

Benchmark with:
- 100, 1000, 10000 documents
- With and without the weights JOIN
- Measure query time delta

### Q3: If SQL-side scoring doesn't work, how does Python re-ranking perform?

Test the fallback: over-fetch from KNN, then re-rank in Python:
```python
raw_results = storage.retrieve_by_vector_similarity(vector, limit=limit * 4)
scored = [(r, compute_final_score(r)) for r in raw_results]
scored.sort(key=lambda x: x[1])
return scored[:limit]
```

### Spike deliverables:
- A standalone test file with benchmarks. It ran only its own trial code, so it was removed once the results below were recorded.
- A written recommendation in the spike results (update this design doc).
- Clear go/no-go for SQL-side scoring.

## Spike Results (STORY-001 — Completed)

### Findings

**SQL-side composite scoring works.** The `LEFT JOIN` on `doc_weights` with a composite `ORDER BY` composes correctly with sqlite-vec's `MATCH` operator. Tombstone filtering via `AND COALESCE(w.tombstoned, 0) = 0` also works within the same query.

**Both approaches produce identical results.** At 200 documents, the SQL and Python approaches returned 100% identical top-10 result sets, confirming functional equivalence.

**Weights change ordering.** Both approaches produce different rankings than pure vector distance, confirming that `usage_score` has a real effect on result ordering.

### Performance Benchmarks

| Scale | Baseline (KNN only) | SQL Composite | Python Re-rank |
|-------|---------------------|---------------|----------------|
| 100 docs | 0.58 ms | 0.82 ms (1.41x) | 0.79 ms (1.36x) |
| 1,000 docs | 1.00 ms | 1.09 ms (1.10x) | 1.08 ms (1.08x) |
| 10,000 docs | 9.59 ms | 9.95 ms (1.04x) | 9.82 ms (1.02x) |

Key observations:
- At small scale (100 docs), both approaches add ~40% overhead — negligible in absolute terms (< 1ms).
- At scale (10K docs), the overhead shrinks to **2-4%** — the KNN search dominates and the JOIN/re-rank cost is amortized.
- SQL and Python approaches perform nearly identically at all scales.

### Recommendation

**Go with SQL-side composite scoring (Approach 1).** It works, it's fast, and it keeps the scoring logic in one place (the query) rather than split across SQL + Python. The `LEFT JOIN` + `COALESCE` pattern handles missing weight rows cleanly, and tombstone filtering composes with the other filters in the subquery that picks the KNN candidates.

The Python re-ranking approach is a viable fallback but offers no performance advantage and adds code complexity. Keep it as a documented alternative in case future sqlite-vec versions change the MATCH operator behavior.

**Searches use this query pattern (STORY-005). `find_nearest` in `src/team_mind_mcp/storage/sqlite/search.py` has the whole query:**
```sql
SELECT d.id, d.uri, d.plugin, d.record_type, d.metadata, v.distance,
       COALESCE(w.usage_score, 0.0) AS usage_score,
       (v.distance - COALESCE(w.usage_score, 0.0) * :weight_influence * decay_factor) AS final_rank
FROM vec_documents v
JOIN documents d ON v.id = d.id
LEFT JOIN doc_weights w ON d.id = w.doc_id
WHERE v.embedding MATCH ? AND k = ?
  AND v.id IN (
      SELECT d.id FROM documents d LEFT JOIN doc_weights w ON d.id = w.doc_id
      WHERE COALESCE(w.tombstoned, 0) = 0
        [AND d.plugin IN (...)]
        [AND d.record_type IN (...)]
        [AND ... for each metadata filter (SPEC-010)]
  )
ORDER BY final_rank ASC
LIMIT ?
```

The conditions stand in the subquery, because a condition outside it applies only after the nearest `k` are picked. Hidden or filtered-out records would then use up those places. `k` is 4 times the limit, but at most 4096, so a well-rated record can pass nearer ones. A limit above 4096 is refused.

## Data Model

### doc_weights table

```sql
CREATE TABLE doc_weights (
    doc_id INTEGER PRIMARY KEY REFERENCES documents(id),
    usage_score REAL DEFAULT 0.0,
    signal_count INTEGER DEFAULT 0,
    last_accessed TEXT,             -- time of the last feedback
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    tombstoned INTEGER DEFAULT 0,
    decay_half_life_days REAL
);

CREATE INDEX idx_doc_weights_tombstoned ON doc_weights(tombstoned);
```

### RecordTypeSpec extension

```python
@dataclass
class RecordTypeSpec:
    name: str
    description: str
    schema: dict = field(default_factory=dict)
    plugin: str = ""
    decay_half_life_days: float | None = None  # None = no decay
    default_reliability: float | None = None   # 0.0 to 1.0, the starting score (SPEC-007)
    submittable: bool = False                  # Callers can send such records in (SPEC-012)
    embed_source: list[str] | None = None      # Payload fields whose text is embedded (SPEC-012)
```

## Signal Model

| Signal | Value | Behavior |
|--------|-------|----------|
| Strong promote | +3 to +5 | Pulls usage_score far up |
| Soft positive | +1 | Pulls usage_score towards +1 |
| Soft negative | -1 | Pulls usage_score towards -1 |
| Strong demote | -3 to -5 | Pulls usage_score far down |
| Tombstone | flag | Set tombstoned=1, excluded from all search results |
| Un-tombstone | flag | Set tombstoned=0, document re-enters results |

Signals are averaged, not added up (STORY-007). A new record has a `signal_count` of 0 and a starting `usage_score`: the caller's `reliability_hint`, or else the record type's `default_reliability`, or else 0.0 (since SPEC-007). Every signal raises `signal_count` by one, with the exception below. The first is added to the starting score, and each later one moves the score by `(signal - usage_score) / signal_count`. So a signal of +1 lowers a score of 4. The score always stays from -5 to +5. A signal other than 0 that is sent along with a tombstone flag counts too. A 0 sent along with one is no rating: only the flag changes. A 0 on its own is a rating, and pulls the score towards 0.

## Feedback Log

The score is an average, so it can't say why a record stands where it does. Each accepted call is therefore also kept by itself, in the same transaction as the change of the score:

```sql
CREATE TABLE feedback_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL,        -- the rated record, or the one that took over its feedback
    uri TEXT NOT NULL,              -- of the whole document, also for a segment
    plugin TEXT NOT NULL,           -- of the rated record
    record_type TEXT NOT NULL,      -- of the rated record
    signal INTEGER NOT NULL,
    tombstone INTEGER,              -- 1 hid the record, 0 showed it again, NULL neither
    reason TEXT,                    -- nullable
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
```

- The score never reads this table.
- `doc_id` and `uri` have an index each.
- A segment's entry has the URI of its parent, because the URI of a segment can change with every edit of the document.
- An entry has no foreign key and outlives its record. When a re-ingested document gives the feedback of an old segment to a new one (`restore_feedback`), the entries get the `doc_id` of the new one, and the `uri` of its document.
- A database from before this table gets it, empty, the next time it is opened.

## Composite Scoring Formula

```
effective_score = usage_score * decay_factor
decay_factor = 0.5 ^ (days_since_creation / decay_half_life_days)
    (if decay_half_life_days is NULL or not above 0, decay_factor = 1.0)

final_rank = vector_distance - (effective_score * weight_influence)
```

Lower `final_rank` is better (closer match + higher weight). The `weight_influence` constant (0.1) controls how much weight affects ranking relative to vector distance.

## MCP Tools

```
provide_feedback(doc_id: int, signal: int, tenant_id: str, reason?: str, tombstone?: bool)
```

- `signal`: integer from -5 to +5
- `reason`: optional freeform text, which is repeated in the reply and kept in `feedback_log`
- `tombstone`: if true, sets tombstoned flag regardless of signal value; if false, clears it
- Returns confirmation with the new usage_score, signal_count and tombstoned flag
- Fails for a document without a weight row, such as a segment parent (SPEC-011), and then keeps nothing

```
list_feedback(uri: str, tenant_id: str, limit?: int)
```

- `uri`: a document, or a segment that it has now. Both give the feedback on the whole document
- `limit`: at most this many entries, 50 by default
- Returns the entries of `feedback_log`, newest first, or an empty list

## Execution Plan

### Task 1: Spike (MUST complete before Tasks 2-4)
- Build benchmark test file.
- Test both scoring approaches against the baseline.
- Write recommendation.
- *Stories:* STORY-001

### Task 2: Weights Table + RecordTypeSpec Extension
- Create doc_weights table in StorageAdapter.initialize().
- Add decay_half_life_days to RecordTypeSpec.
- Auto-create weight row on save_payload.
- *Stories:* STORY-002, STORY-004

### Task 3: Feedback Tool
- Build FeedbackPlugin.
- Expose the provide_feedback and list_feedback MCP tools.
- Wire into CLI.
- *Stories:* STORY-003

### Task 4: Composite Scoring (approach from spike)
- Integrate into retrieve_by_vector_similarity.
- Exclude tombstoned documents.
- *Stories:* STORY-005, STORY-006
