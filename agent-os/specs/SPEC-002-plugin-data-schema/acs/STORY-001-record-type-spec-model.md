# STORY-001: Record Type Specification Model — Acceptance Criteria

> ACs for defining the RecordTypeSpec dataclass and extending plugin interfaces with an optional `record_types` property.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | RecordTypeSpec Dataclass Fields | Happy path |
| AC-002 | Plugin Declares Record Types | Happy path |
| AC-003 | Record Types Property Defaults Empty | Edge case |
| AC-004 | Schema Is a Required, Enforced Dict | Validation |

---

## Acceptance Criteria

### AC-001: RecordTypeSpec Dataclass Fields

**Given** the `RecordTypeSpec` dataclass is defined
**When** a new instance is created with `name`, `description`, and `schema`
**Then** all three fields are accessible on the instance
**And** the fields match the values provided at construction

---

### AC-002: Plugin Declares Record Types

**Given** a plugin that implements `ToolProvider` or `IngestListener`
**When** the plugin overrides the `record_types` property
**Then** it returns a list of `RecordTypeSpec` instances
**And** each spec has a non-empty `name` and `description`

---

### AC-003: Record Types Property Defaults Empty

**Given** a plugin that does NOT override the `record_types` property
**When** the `record_types` property is accessed
**Then** it returns an empty list
**And** no error is raised

---

### AC-004: Schema Is a Required, Enforced Dict

**Given** a `RecordTypeSpec` (named `DoctypeSpec` until SPEC-009) with a `schema` containing JSON Schema field definitions
**When** the schema is accessed
**Then** it is a plain `dict` with string keys
**And** it can be serialized to JSON without error
**And** since SPEC-012, a record type without a usable schema is refused when its plugin is registered, and `write_record` refuses a payload that doesn't match the schema
