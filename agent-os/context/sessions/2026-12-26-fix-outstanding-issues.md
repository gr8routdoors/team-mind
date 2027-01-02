# Session: Fixing the outstanding issues

> Date: 2026-12-26 | Participants: Devon, Claude

---

## Summary

An audit compared the items marked as completed with the code. This session closed the gaps it found, in PR 27 to 65, except the few listed at the end. A second look at the finished code found more bugs, fixed in PR 66 to 79 and 82. Each pull request changed one thing, and was merged once the tests passed and a review found no blocker or major problem.

---

## Decisions Made

- **Order** (Devon): tests on every pull request, then the two security holes, then the other gaps, one at a time. Quality cleanup, the review queue and the Curator come after that.
- **One kind of change per pull request** (Devon): it either changes behavior or restructures code.
- **Search model** (Claude): all-mpnet-base-v2 on the local computer, run by ONNX Runtime. No text leaves the computer, and PyTorch isn't needed.
- **Starting scores** (Claude): the first rating is added to the starting score instead of replacing it.
- **Reasons for ratings** (Devon): they are kept, as metadata for governance. `list_feedback` returns them.

---

## What changed for someone who uses Team Mind

- Search finds texts that mean the same in other words. The first ingest or search downloads the model once, about 440 MB.
- A database from before this change needs `team-mind-mcp reindex` once. A search says so until then.
- Every tool can reach every tenant, and tenant ids that can't name a folder are refused.
- An ingestion says what became of each item, and one bad item no longer stops the others.
- A file has one address, whichever path leads to it, and `#part` stands for the whole file or page. A link to a file is a document of its own. The command stores the linked file when it is given a link without a known extension.
- When two programs ingest one address at once, a text that was sent in stays with the record that was made from it, and an older version of a file no longer replaces a newer one.
- A sent text is kept when its record is only updated in place, and Windows line endings give the same paragraphs as others.
- `ingest` exits with 1 if a target doesn't exist, or if it or anything within a folder can't be read, and stores the others. The server names what it can't read in a folder too.
- A plugin whose record type is an object that another plugin uses too is refused.
- A built-in Markdown plugin that is removed stays removed after a restart.
- Editing a file keeps the ratings and the hidden status of the paragraphs that stayed.
- With a custom database name, earlier data is opened with `database.sqlite` in that folder. The command says so once.
- A plugin whose settings don't fit is left out at the next start, with a warning.

---

## Learnings & Context to Preserve

- `PRAGMA user_version` in a tenant's database says which vectors it holds. Raise `VECTORS_VERSION` in `embedding.py` whenever the vectors change.
- Most tests use a tiny stand-in for the model (`tests/small_model.py`). It only knows equal texts. The tests in `tests/e2e/test_search_by_meaning.py` that check meaning need the real model from huggingface.co.
- Don't `await` or embed inside `storage.transaction()`. (Since SPEC-013 there is no such call. Each call to the store is a whole step.)
- Each plugin has its own copy of a text that was sent in, written together with its record (`sent_texts.py`). Change that code only with tests for two ingests at once.
- SQLite can undo a whole transaction by itself, for example when the disk is full. `transaction()` notices that and raises. (It is in `storage/sqlite/data_file.py` since SPEC-013.)

---

## Open Questions & Next Steps

For Devon:

- [x] Some acceptance criteria no longer described the code. With Devon's approval they now do: SPEC-001 S001 AC-001, S002 AC-002, S003 AC-001 and AC-002, S005 AC-001; SPEC-002 S001 AC-004, S006 AC-005; SPEC-003 S004 AC-004, S005 AC-003; SPEC-004 S002 AC-002, AC-003 and AC-005; SPEC-006 S003 AC-001; SPEC-007 S006 AC-002; SPEC-009 S003 AC-003, S004 AC-003, S005 AC-008; SPEC-010 S005; SPEC-012 S006 AC-004. Three neighbors with the same flaw went along: SPEC-004 S002 AC-004, SPEC-006 S003 AC-002 and SPEC-009 S004 AC-004. The review of the roadmap turned up three more: SPEC-001 S006 AC-001 and S008 AC-002, and SPEC-012 S001 AC-003.
- [x] `mission.md` presented the vetting of golden documents and the detection of contradictions as features. It now names them as planned.

Known and left as they are:

- [x] SPEC-005 STORY-003 was marked `failing`, because AC-003 and AC-004 asked the platform to set `content_changed`. They now follow ADR-004, which leaves the comparison to each plugin, so the story passes.
- [ ] Some test docstrings still have the old titles of criteria.
- [x] Without the model, a bulk ingestion tried the download again for every file. A failed download now counts for a minute.
- [x] `get_parent_aggregate_score` and `delete_by_id` were only called by tests. They went with SPEC-013.
- [x] A built-in Markdown plugin that was removed, or added again with other settings, was back with its original ones after a restart. What was done with the plugin tools now lasts.
- [ ] With a Python whose `sqlite3` can't load extensions, the error is a bare `AttributeError` that doesn't name the cause. This goes away with the move to Postgres.
- [ ] A database from before the weighting feature has records without a weight row. `reindex` skips them, and they can't be rated. Nobody has such a database.
- [x] The roadmap's statuses waited for PR 26. They now match the code.

---

_Recorded by: Claude_
