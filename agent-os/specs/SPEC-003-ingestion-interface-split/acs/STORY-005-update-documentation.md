# STORY-005: Update Documentation — Acceptance Criteria

> ACs for ensuring all documentation reflects the three-interface model.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Plugin Developer Guide Updated | Happy path |
| AC-002 | System Overview Updated | Happy path |
| AC-003 | IngestListener Is Named Only as History | Validation |

---

### AC-001: Plugin Developer Guide Updated

**Given** the plugin developer guide at `agent-os/context/architecture/plugin-developer-guide.md`
**When** it is read
**Then** it documents all three interfaces: `ToolProvider`, `IngestProcessor`, `IngestObserver`
**And** it includes code examples for each
**And** it explains when to use each interface

---

### AC-002: System Overview Updated

**Given** the system overview at `agent-os/context/architecture/system-overview.md`
**When** it is read
**Then** it references the two-phase ingestion pipeline
**And** it distinguishes between processors and observers

---

### AC-003: IngestListener Is Named Only as History

**Given** the full codebase including docs, specs, and source
**When** searched for the string "IngestListener"
**Then** no source code uses it, and no doc presents it as a current name
**And** it is left only where the history is told: in ADR-002, in the specs written before or for the rename (SPEC-001 to SPEC-003), and in the test that the old name can't be imported
