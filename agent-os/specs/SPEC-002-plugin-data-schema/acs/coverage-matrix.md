# Coverage Matrix

## Story Coverage

| Story | Happy | Validation | Edge | Error | Integration |
|-------|-------|------------|------|-------|-------------|
| STORY-001 | AC-001, AC-002 | AC-004 | AC-003 | — | — |
| STORY-002 | AC-001, AC-004 | AC-003 | — | — | AC-002 |
| STORY-003 | AC-001, AC-002, AC-003, AC-004, AC-005 | — | AC-007, AC-008 | — | AC-006 |
| STORY-004 | AC-001, AC-002, AC-003, AC-004 | — | AC-005 | — | AC-006 |
| STORY-005 | AC-001, AC-002, AC-003, AC-004, AC-005 | AC-007 | AC-008 | — | AC-006 |
| STORY-006 | AC-001, AC-002, AC-003, AC-004 | — | — | — | AC-005, AC-006 |

## Summary

- Total stories: 6
- Total ACs: 36
- Coverage gaps: None — error paths are minimal since this is a schema/model layer. Schemas are enforced since SPEC-012.
- Design principle: The searches in StorageAdapter and the MCP tools filter by lists. The PluginRegistry catalog methods look up one name.
