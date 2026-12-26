# STORY-004: MarkdownPlugin

## Acceptance Criteria

### AC-001: Import updated
- `from team_mind_mcp.server import ..., DoctypeSpec` → `RecordTypeSpec`.

### AC-002: doctypes property renamed
- `MarkdownPlugin.doctypes` property renamed to `record_types`.
- Returns `list[RecordTypeSpec]` (was `list[DoctypeSpec]`).
- `DoctypeSpec(name="markdown_chunk", ...)` → `RecordTypeSpec(name="markdown_chunk", ...)`.

### AC-003: Chunk writes updated
- `MarkdownPlugin` writes each chunk under the record type `markdown_chunk`, through `write_record` (since SPEC-012). No call passes `doctype`.

### AC-004: delete_by_uri calls updated
- `delete_by_uri` is called with `record_type`, not `doctype`. Since SPEC-011 that is `record_type="markdown_source"`: deleting the parent document deletes its chunks.

### AC-005: process_bundle local variable updated
- Any local variable named `doctype_names` in `process_bundle` → `record_type_names` (if applicable).

### AC-006: IngestionEvent updated
- `IngestionEvent(plugin=self.name, doctype="markdown_chunk", ...)` → `record_type="markdown_chunk"`.

### AC-007: Tests pass
- `test_markdown_plugin.py` updated to use `record_type` field names.
- `test_markdown_semantic.py` updated to use `record_type` field names.
- All MarkdownPlugin tests pass with no regressions.
