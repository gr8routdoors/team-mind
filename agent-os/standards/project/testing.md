# Project Testing Standards

## Core Testing Tooling
This project uses pure **`pytest`** as the primary testing framework. We reject Cucumber-style `.feature` files and fragmented step definitions in favor of highly readable, inline BDD tests.

## Commands
*Ensure all commands are prefixed with `uv run` to guarantee isolated execution.*

- **Run all tests:** `uv run pytest`
- **Run specific test file:** `uv run pytest tests/core/test_mcp_gateway.py`
- **Verbose output (to see print statements):** `uv run pytest -vv -s`
- **Run every check that a pull request runs:** `uv run ruff format --check && uv run ruff check && uv run pyright && uv run pytest`

An `async def test_...` needs no mark: pytest runs it as it is.

## Testing Philosophy

### Behavior-Driven Development (BDD) via Inline Pytest
- Acceptance Criteria generated during the `/derive-acs` phase **MUST** be mapped directly to `pytest` test functions.
- We do not use `pytest-bdd`. The "Feature file" concept is redundant since our ACs are already documented in markdown.
- Tests should be written in a single location with clear structural comments (`# Given`, `# When`, `# Then`) dividing the setup, execution, and assertion phases.
- Test names should clearly reference the AC they cover.

### Shared Helpers
- Helpers that several test files use are plain modules in `tests/`, such as `ingesting.py`, `stored.py`, `tool_calls.py` and `stand_ins.py`. Look there before you write a new one. Fixtures that every test gets are in `tests/conftest.py`.
- `stored.py` saves, rates and finds records through the storage interface, so it works with any store. A test that has to see or change what the interface doesn't show uses `looking_inside.py`. Apart from the SQLite store's own tests, only that helper and `installation.py` know the tables.

### Unit tests
- Fast, isolated unit tests for core deterministic logic (e.g., chunking logic, URI parsing).
- **Mocking:** Use `unittest.mock` strictly to isolate tests from network access, disk I/O, or LLM inference. Validating logic should not require a live internet connection.

### Integration Tests
- Verify actual integrations with external systems or DBs. 
- Storage is always tested on a real database in a temporary folder, with the real `sqlite-vec` extension, never on a mock.

### Storage Tests
- **`tests/core/storage/`** holds what every store has to do. These tests only use the interface in `storage/interface.py`, and run once for each store in `tests/stores.py`. A new store gets all of them by adding its own `StoreUnderTest` to `STORES` there.
- **`tests/core/sqlite/`** holds what is true of the SQLite store alone: its files, tables and indexes, databases from earlier versions, and how it shares a file with other programs.
- Test new behavior of a store in the shared folder whenever the interface shows it. `tests/core/test_store_boundary.py` checks that nothing else imports SQLite, apart from the two helpers above, and that only the command line chooses the store.

### End-to-End Tests (`tests/e2e/`)
- Each test starts the real command line or the real server in a temporary folder and uses it as a person or an MCP client would. None of them import Team Mind's own classes; the sample plugins in `tests/e2e/plugins/` use only what the plugin developer guide documents.
- The plugin developer guide's examples run there too (`test_guide_examples.py`). Those that hold a whole plugin must also pass Ruff and strict Pyright, like the project's own code.
- **A roadmap item counts as complete only when one of these tests proves it.** Each file names the roadmap items it covers.
- **Known gaps:** a test for something Team Mind promises but does not do yet carries `@known_gap("...")`. The run still passes while the gap is open, and fails as soon as the test starts passing. Remove the mark in the same pull request as the fix. List the open gaps with `uv run pytest tests/e2e -rx`.

### Isolation
- `tests/conftest.py` gives every test an empty home folder, so no test reads or writes the real `~/.team-mind`. Tests that need a data folder use `tmp_path`, never a fixed path such as `/tmp/...`.

### The Search Model
- Tests use a tiny stand-in for the search model (`tests/small_model.py`). It gives equal texts equal vectors, and knows nothing about meaning. So search tests that use it ask for a stored text word for word.
- `tests/e2e/test_search_by_meaning.py` has the one test that needs the real model. It downloads about 440 MB to the usual Hugging Face cache once, and fails where huggingface.co can't be reached.

### Continuous Integration
- `.github/workflows/tests.yml` runs the format check, Ruff, Pyright and then the whole suite on every pull request and on `main`, on the oldest supported Python and a current one. It keeps the search model between runs.

## Quality Gates
Test pass rate ensures behavioral correctness, but quality involves more than just passing tests:
- **Type Checking:** `uv run pyright` must report nothing, in strict mode, for source and tests alike.
- **Linting & Formatting:** `uv run ruff check` and `uv run ruff format --check` must report nothing. Lines hold up to 88 characters, and no function is over 15 in complexity or branches.
- **No exceptions:** there is no list of ignored rules or files, and no `noqa` or `type: ignore` comments. Change the code instead.
- **Readability:** code should read like a plain description of what it does. Passing the checks is the least of it.
