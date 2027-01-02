# STORY-001: Refuse what not every store can keep — Acceptance Criteria

> Three rules about records, which hold in the SQLite store first, so that both stores pass the same tests.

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
| AC-007 | A score that has faded away counts as nothing | Business rule |

---

## Acceptance Criteria

### AC-001: A record of exactly 10 MB is stored

**Given** a record whose metadata is exactly 10,000,000 bytes, counted as the design says
**When** it is saved and read back
**Then** it is the same to the last character
**And** so is one of the same size in Chinese characters, whose escapes would take more room.

---

### AC-002: A larger record is refused

**Given** metadata or a sent text of 10,000,001 bytes
**When** it is saved
**Then** a `RecordTooLargeError` names the size and the limit, and says what to do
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

**Given** three records for `submit_structured`, the second with NaN and the third too large, and then three texts for an ingestion, the second too large
**When** they are sent in
**Then** the others are stored, and nothing of the refused ones
**And** the answer says for each of them why.

---

### AC-006: Every other value comes back the same

**Given** metadata with fields in an unusual order, 3 and 3.0, very large and very small numbers, a NUL character and half of a surrogate pair
**When** it is saved and read back
**Then** the order, the types and every character are the same.

---

### AC-007: A score that has faded away counts as nothing

**Given** rated records that are 99, 101 and 5,000 of their half-lives old
**When** they are ranked, by meaning and by score
**Then** no error is raised, and the last two count as if their score was 0.
