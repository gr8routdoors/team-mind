# Session: Fixing the outstanding issues

> Date: 2026-12-26 | Participants: Devon, Claude

---

## Summary

An audit compared the items marked as completed with the code. This session closed the gaps it found, in PR 27 to 63, except the few listed at the end. Each pull request changed one thing, and was merged once the tests passed and a review found no blocker or major problem.

---

## Decisions Made

- **Order** (Devon): tests on every pull request, then the two security holes, then the other gaps, one at a time. Quality cleanup, the review queue and the Curator come after that.
- **One kind of change per pull request** (Devon): it either changes behavior or restructures code.
- **Search model** (Claude): all-mpnet-base-v2 on the local computer, run by ONNX Runtime. No text leaves the computer, and PyTorch isn't needed.
- **Starting scores** (Claude): the first rating is added to the starting score instead of replacing it.

---

## What changed for someone who uses Team Mind

- Search finds texts that mean the same in other words. The first ingest or search downloads the model once, about 440 MB.
- A database from before this change needs `team-mind-mcp reindex` once. A search says so until then.
- Every tool can reach every tenant, and tenant ids that can't name a folder are refused.
- An ingestion says what became of each item, and one bad item no longer stops the others.
- Editing a file keeps the ratings and the hidden status of the paragraphs that stayed.
- With a custom database name, earlier data is opened with `database.sqlite` in that folder. The command says so once.
- A plugin whose settings don't fit is left out at the next start, with a warning.

---

## Learnings & Context to Preserve

- `PRAGMA user_version` in a tenant's database says which vectors it holds. Raise `VECTORS_VERSION` in `embedding.py` whenever the vectors change.
- Most tests use a tiny stand-in for the model (`tests/small_model.py`). It only knows equal texts. The tests in `tests/e2e/test_search_by_meaning.py` that check meaning need the real model from huggingface.co.
- Don't `await` or embed inside `storage.transaction()`.
- SQLite can undo a whole transaction by itself, for example when the disk is full. `transaction()` notices that and raises.

---

## Open Questions & Next Steps

For Devon:

- [ ] Should a new table keep the reasons that are given with ratings? They are accepted and not stored today (SPEC-004 STORY-003).
- [ ] Some acceptance criteria no longer describe the code. Changing them needs Devon's approval: SPEC-001 S002 AC-002, S003 AC-001 and AC-002, S005 AC-001; SPEC-002 S001 AC-004 (only its title), S006 AC-005; SPEC-003 S004 AC-004, S005 AC-003; SPEC-004 S002 AC-002, AC-003 and AC-005; SPEC-006 S003 AC-001; SPEC-007 S006 AC-002; SPEC-009 S003 AC-003, S004 AC-003, S005 AC-008; SPEC-010 S005; SPEC-012 S006 AC-004.
- [ ] `mission.md` presents the vetting of golden documents and the detection of contradictions as features. Neither exists yet.

Known and left as they are:

- [ ] Two stories are marked `failing`, because the code doesn't do yet what they ask: SPEC-004 STORY-003 AC-006 (reasons aren't kept) and SPEC-005 STORY-003 AC-003 and AC-004 (`content_changed` is always `None`).
- [ ] Without the model, a bulk ingestion tries the download again for every file.
- [ ] `get_parent_aggregate_score` and `delete_by_id` are only called by tests.
- [ ] A built-in Markdown plugin that was removed and added again has its original settings after a restart, and the log has a warning about it.
- [ ] The roadmap's statuses wait for PR 26.

---

_Recorded by: Claude_
