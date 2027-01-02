"""
SPEC-001 / STORY-006: CLI Configuration & Environment Variables
SPEC-001 / STORY-007: Bulk CLI Ingestion Subcommand
"""

from pathlib import Path

import pytest
from command_line import run_command
from files import write_file
from looking_inside import read_records

from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage


@pytest.mark.parametrize(
    ("option", "variable", "folder"),
    [
        pytest.param("chosen", None, "chosen", id="AC-001 the option"),
        pytest.param(
            "chosen/database.sqlite", None, "chosen", id="AC-001 a name for its folder"
        ),
        pytest.param(None, "set", "set", id="AC-002 the variable"),
        pytest.param("chosen", "set", "chosen", id="AC-002 both"),
    ],
)
def test_the_database_is_where_it_was_asked_for(
    tmp_path: Path,
    page: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str | None,
    variable: str | None,
    folder: str,
) -> None:
    """
    STORY-006 / AC-001: Global Database Path Configuration
    STORY-006 / AC-002: Environment Variable Fallback
    """
    # Given a path for the database as an option, as a variable, or as both
    if variable:
        monkeypatch.setenv("TEAM_MIND_DB_PATH", str(tmp_path / variable))
    options = ["--db-path", str(tmp_path / option)] if option else []

    # When a page is ingested
    status = run_command(*options, "ingest", str(page))

    # Then the one database is there, and the option goes before the variable
    assert status == 0
    assert list(tmp_path.glob("*/system.sqlite")) == [
        tmp_path / folder / "system.sqlite"
    ]

    # And the command names its path
    named = tmp_path / (option or variable or "")
    assert f"Ingesting targets into {named} " in capsys.readouterr().err


def test_the_database_is_in_the_home_folder_by_default(
    isolated_home: Path, page: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """
    STORY-006 / AC-003: Default Fallback Path
    """
    # Given a home folder without a database, and no path for one
    folder = isolated_home / ".team-mind"
    assert not folder.exists()

    # When a page is ingested
    status = run_command("ingest", str(page))

    # Then the database is in a folder of its own there, and the command names it
    assert status == 0
    assert (folder / "system.sqlite").is_file()
    assert f"Ingesting targets into {folder / 'database.sqlite'} " in (
        capsys.readouterr().err
    )


def test_a_folder_is_ingested_with_its_subfolders(
    tmp_path: Path,
    storage: SqliteStorage,
    records: SqliteRecordStore,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    STORY-007 / AC-002: Recursive Directory Resolution
    """
    # Given a folder with a page, and a subfolder with another
    (tmp_path / "subfolder").mkdir()
    top = write_file(tmp_path / "top.md", "At the top.")
    nested = write_file(tmp_path / "subfolder" / "nested.md", "Further down.")

    # When the folder is ingested
    status = run_command("--db-path", storage.folder, "ingest", str(tmp_path))

    # Then both pages are stored under their own addresses
    documents = read_records(records, "markdown_source")
    assert sorted(document.uri for document in documents) == sorted([top, nested])

    # And the command says so
    reported = capsys.readouterr().err
    assert "Resolved 2 URIs" in reported
    assert "Stored 2 items." in reported
    assert status == 0


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[SqliteRecordStore]:
    """The records that someone waited for until a search finds them."""
    waited_for: list[SqliteRecordStore] = []

    async def note(records: SqliteRecordStore) -> None:
        waited_for.append(records)

    monkeypatch.setattr(SqliteRecordStore, "wait_until_findable", note)
    return waited_for


@pytest.mark.parametrize("command", ["ingest", "reindex"])
def test_a_command_ends_once_a_search_finds_what_it_stored(
    command: str, page: Path, storage: SqliteStorage, waits: list[SqliteRecordStore]
) -> None:
    # Given a database, and a page
    # When a command stores something, then it waits for what it stored
    targets = [str(page)] if command == "ingest" else []
    assert run_command("--db-path", storage.folder, command, *targets) == 0
    assert len(waits) == 1


def test_nothing_to_read_for_a_new_tenant_is_named(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given an address that isn't one, and a tenant that isn't there yet
    # When it is ingested for that tenant
    status = run_command("ingest", "http://[bad/page.md", "--tenant-id", "new")

    # Then the command says so
    assert "Not stored: http://[bad/page.md" in capsys.readouterr().err
    assert status == 1


def test_a_web_address_that_does_not_answer_is_named(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    STORY-007 / AC-003: Remote URI Pass-through
    """
    # Given the address of a page that no site answers for
    address = "http://127.0.0.1:9/api.md"

    # When it is ingested
    status = run_command("ingest", address)

    # Then it was asked for as it is, and the command says that it isn't stored
    reported = capsys.readouterr().err
    assert "Resolved 1 URIs" in reported
    assert f"Not stored: {address}" in reported
    assert status == 1
