# Session: PR 25 (SPEC-012) review and fixes

> Date: 2026-12-26 | Participants: Devon, Claude

---

## Summary

Goldfish reviewers read PR 25 cold. They found one blocker and several major problems in the SPEC-012 code and docs. All are fixed on the PR branch, each code fix with a test, and fresh reviewers then checked the fixes.

---

## What was fixed

- **Blocker:** `write_record` with a pipeline context could overwrite a record of another type under the same URI. Identity is now always `(uri, plugin, record_type)`.
- **Batch push:** one malformed or unstorable record no longer sinks its siblings. A raising observer is logged and no longer hides the results.
- **Schemas:** registration rejects a schema that is invalid or not for an object, because it would validate nothing.
- **Updates:** version, types, parent and vector are refreshed on update. The declared decay is applied on insert.
- **Inline content:** two different sources for one URI are rejected, and content that no plugin accepts is reported as not stored. The tool schema no longer has a top-level `anyOf`, which some model APIs refuse.
- **`get_full_document`:** a stored record or inline document under a URI that can't be fetched (`mem://`, `service://`) is returned as JSON.
- **MarkdownPlugin:** the parent's content hash is stored after its last segment. Before, an ingestion that failed or was killed part way left the source marked as done, so the next one skipped it and its content was lost.
- **Docs:** the plugin developer guide, system overview, ADR-011 and SPEC-012 now match the code. The JSON Schema decision stands, but ADR-011 no longer says that MongoDB takes the schemas unchanged: they need translating.

---

## Learnings & Context to Preserve

- `mcp>=1.0.0` has no upper bound, and `mcp` 2.x breaks the gateway. Use the locked environment (`uv sync --locked`).
- The MCP SDK validates arguments against a tool's `inputSchema` before our code runs, so a record that lacks a required field is refused with its whole batch.
- A parent's `content_hash` marks its source as done. Store it last.

---

## Open Questions & Next Steps

Candidates for the "fix outstanding issues" milestone:

- [ ] Tenant ids become directory names without validation: `x/../default` reaches the default tenant, and `../../name` leaves the base folder.
- [ ] No bundled MCP tool reads a tenant other than the default one, though ingestion and push can write to any.
- [ ] `get_full_document` returns an arbitrary row when several share a URI, and ignores a stored record under a dead `file:` or `http(s):` URI.
- [ ] Re-ingesting a changed source deletes the old version before the new one is stored, so a failure leaves neither until the source is ingested again. One transaction per source would fix it.
- [ ] If one URI of an ingestion fails, the others stay stored but observers get no event for them.
- [ ] `mcp` needs an upper bound in `pyproject.toml`.
- [ ] `reliability_hint` range is documented but not enforced.
- [ ] The rest of `known_followups` in SPEC-012 `stories.yml`.

---

_Recorded by: Claude_
