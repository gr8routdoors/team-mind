# Session: Python quality and the storage interface

> Date: 2027-01-01 | Participants: Devon, Claude

---

## Summary

This session did section 2 of the roadmap, in PR 84 to 115. The source and the tests pass Ruff, the format check and Pyright strict with no ignore list, and every pull request is checked for it. Storage is behind an interface (SPEC-013, ADR-012), with SQLite as the first store. Nothing changed for someone who uses Team Mind, apart from three small bugs that were fixed.

---

## Decisions Made

- **The storage interface as designed** (Devon): whole steps in place of transactions, awaited calls, filters that only ask for equality, records of up to 10 MB. SPEC-013 lists all eight choices that are costly to change later.
- **No ratchet and no ignore list** (Devon): everything was fixed, in the tests too. Lines have 88 characters at most.
- **Order** (Devon): set up and sweep, test setup, types, storage interface, other structure, words, strict checks. Most of the other structure and the words, and the checks, came before the storage interface, because they didn't depend on its design.
- **`store_sources`** (Claude): what MarkdownPlugin did to replace a source is now one call for every plugin.

---

## What changed for someone who uses Team Mind

- Settings that stand outside a plugin in `~/.team-mind.toml` are ignored with a warning. They used to stop the start. (PR 92)
- `provide_feedback` takes a whole number that is written with a decimal point, such as 3.0. (PR 93)
- A metadata filter whose field name ends in a line break is refused, like any other name with something else in it than letters, digits and underscores. (PR 94)

## What changed for someone who writes a plugin

- `bundle.storage` is now `bundle.records`, a `RecordStore`, and every call to it is awaited. Plugins with tools get the `Storage` in their constructor.
- `transaction()` is gone. A source with segments is stored with `store_sources`.
- The table in SPEC-013's `design.md` lists what each of the earlier calls became.

---

## Learnings & Context to Preserve

- **`uv run` installs the project's packages before it runs anything.** A packaging test started the command that way, and so installed them whenever the tests ran. Since PR 100 that test starts the command that is installed already. Only `uv build`, in the other packaging test, still fetches the build tool.
- The tests in `tests/core/storage/` run on every store in `tests/stores.py`, and only use the interface. Checks of tables and files belong in `tests/core/sqlite/`. `tests/core/test_store_boundary.py` holds both to that.
- To look inside SQLite's files, other tests use the helpers in `tests/looking_inside.py` and `tests/installation.py`.
- The examples in the plugin guide that run as tests pass the same checks as the code.
- A call to the store must not wait for anything halfway. SQLite's store relies on that to keep a file open during a call.

---

## Open Questions & Next Steps

- [ ] Next is Postgres (roadmap section 3). Its spec has to settle how tenants are kept apart, how a person tells Team Mind which database to use, how the tests get one, and what happens to records over 10 MB.
- [ ] `team-mind-mcp` without a command prints "Team Mind MCP Server initializing..." and ends with 0, without doing anything.
- [ ] Metadata may hold NaN and infinity, which JSON doesn't have. SQLite keeps them. Postgres will refuse them in a `json` column.
- [ ] Some older specs name storage calls that are gone. They have a note at the top that leads to the table in SPEC-013.

---

_Recorded by: Claude_
