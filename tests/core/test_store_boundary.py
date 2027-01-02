"""Only the SQLite store knows that there is SQLite.

SPEC-013 / STORY-007: One Set of Storage Tests for Every Store

Another store can take its place because nothing else imports it, apart from the
command line, which chooses the store.
"""

import ast
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).parents[2]
SOURCE = ROOT / "src" / "team_mind_mcp"
TESTS = ROOT / "tests"

SQLITE = {"sqlite3", "sqlite_vec"}
SQLITE_STORE = "team_mind_mcp.storage.sqlite"


def test_only_the_sqlite_store_uses_sqlite() -> None:
    assert _files_that_import(_is_sqlite, SOURCE) <= _files_in(
        SOURCE / "storage" / "sqlite"
    )


def test_only_the_command_line_chooses_the_store() -> None:
    others = _files_that_import(_is_the_sqlite_store, SOURCE) - _files_in(
        SOURCE / "storage" / "sqlite"
    )
    assert others == {SOURCE / "cli.py"}


def test_only_the_tests_of_the_sqlite_store_look_inside_its_files() -> None:
    """Two helpers do it for the other tests, so its tables are known in one place."""
    helpers = {TESTS / "looking_inside.py", TESTS / "installation.py"}
    others = _files_that_import(_is_sqlite, TESTS) - _files_in(
        TESTS / "core" / "sqlite"
    )
    assert others == helpers


def test_the_shared_storage_tests_work_for_any_store() -> None:
    """They, and the helpers they use, know a store by its interface only."""

    def is_of_one_store(module: str) -> bool:
        return (
            _is_sqlite(module)
            or _is_the_sqlite_store(module)
            or module.split(".")[0] == "looking_inside"
            or module == "stores.SqliteUnderTest"
        )

    helpers = {TESTS / "stored.py", TESTS / "ingesting.py"}
    shared = _files_in(TESTS / "core" / "storage") | helpers
    assert _files_that_import(is_of_one_store, TESTS) & shared == set()


def _is_sqlite(module: str) -> bool:
    return module.split(".")[0] in SQLITE


def _is_the_sqlite_store(module: str) -> bool:
    return f"{module}.".startswith(f"{SQLITE_STORE}.")


def _files_in(folder: Path) -> set[Path]:
    return set(folder.rglob("*.py"))


def _files_that_import(wanted: Callable[[str], bool], folder: Path) -> set[Path]:
    """The Python files in a folder that import a module which is ``wanted``."""
    return {
        file
        for file in _files_in(folder)
        if any(wanted(module) for module in _imported_by(file))
    }


def _imported_by(file: Path) -> set[str]:
    """Each module that a file imports, and each name that it takes from one."""
    modules: set[str] = set()
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"a relative import in {file}"
            modules |= {f"{node.module}.{name.name}" for name in node.names}
    return modules
