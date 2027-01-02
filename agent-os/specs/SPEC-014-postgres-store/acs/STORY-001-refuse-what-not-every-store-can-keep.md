# STORY-001: Refuse what not every store can keep — Acceptance Criteria

> Two rules about records, which hold in the SQLite store first, so that both stores pass the same tests.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | A record of exactly 10 MB is stored | Edge case |
| AC-002 | A larger record is refused | Validation |
| AC-003 | NaN and infinity are refused | Validation |
| AC-004 | Anything else without a form in JSON is refused | Validation |
| AC-005 | One refused record doesn't stop the others | Integration |
| AC-006 | Every other value comes back the same | Happy path |

---

## Acceptance Criteria

### AC-001: A record of exactly 10 MB is stored

**Given** a record whose metadata is exactly 10,000,000 bytes, as JSON in UTF-8
**When** it is saved and read back
**Then** it is the same to the last character
**And** the same size in Chinese characters, whose escapes take more room, is stored too.

---

### AC-002: A larger record is refused

**Given** metadata or a sent text of 10,000,001 bytes
**When** it is saved
**Then** a `RecordTooLargeError` names the size and the limit
**And** nothing has changed.

---

### AC-003: NaN and infinity are refused

**Given** metadata with NaN, infinity or minus infinity, also deep inside a list or object
**When** it is saved
**Then** a `TypeError` names the problem
**And** nothing has changed.

---

### AC-004: Anything else without a form in JSON is refused

**Given** metadata with a set, with an object that contains itself, or with a number of 5,000 digits
**When** it is saved
**Then** a `TypeError` is raised, and nothing has changed.

---

### AC-005: One refused record doesn't stop the others

**Given** three records for `submit_structured`, the second with NaN and the third too large
**When** they are submitted
**Then** the first is stored
**And** the answer says for each of the other two why it isn't.

---

### AC-006: Every other value comes back the same

**Given** metadata with fields in an unusual order, 3 and 3.0, very large and very small numbers, a NUL character and half of a surrogate pair
**When** it is saved and read back
**Then** the order, the types and every character are the same.
