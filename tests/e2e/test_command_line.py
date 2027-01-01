"""Using the ``team-mind-mcp`` command line.

Roadmap items: bundle ingestion pipeline, embedded storage engine, plugin
lifecycle management.
"""

import json
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from installation import TeamMind

KEYS = "Rotate the signing keys every quarter."
WHALES = "Blue whales sing at very low frequencies."


async def stored_chunks(team_mind: TeamMind) -> set[str]:
    """Every paragraph the server can see."""
    async with team_mind.server() as client:
        found = await client.search("anything", limit=100)
    return {record["metadata"]["chunk"] for record in found}


async def test_ingested_folder_is_searchable_from_the_server(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a folder with a subfolder
    (notes / "keys.md").write_text(KEYS)
    (notes / "sea").mkdir()
    (notes / "sea" / "whales.md").write_text(WHALES)

    # When the command line ingests it
    done = team_mind.run("ingest", str(notes))

    # Then it succeeds, and the server finds both files
    assert done.returncode == 0, done.stderr
    assert await stored_chunks(team_mind) == {KEYS, WHALES}


async def test_the_installed_command_starts_the_server(team_mind: TeamMind) -> None:
    # Given the command that installing the package adds
    installed = shutil.which("team-mind-mcp", path=Path(sys.executable).parent)
    assert installed

    # When a client starts the server with it
    async with replace(team_mind, command=(installed,)).server() as client:
        tools = await client.tools()

    # Then the server answers
    assert "semantic_search" in tools


async def test_the_settings_file_limits_what_markdown_takes(
    team_mind: TeamMind, notes: Path, isolated_home: Path
) -> None:
    # Given a settings file that keeps the markdown plugin to one semantic type
    (isolated_home / ".team-mind.toml").write_text(
        '[markdown_plugin]\nsemantic_types = ["architecture_docs"]\n'
    )
    keys, whales = notes / "keys.md", notes / "whales.md"
    keys.write_text(KEYS)
    whales.write_text(WHALES)

    # When notes are ingested with and without that type, by command
    team_mind.run("ingest", str(keys))
    team_mind.run("ingest", str(whales), "--semantic-type", "architecture_docs")

    # Then only the one of that type is stored
    assert await stored_chunks(team_mind) == {WHALES}

    # And the server keeps to it too
    async with team_mind.server() as client:
        await client.ingest(keys)
        assert [r["metadata"]["chunk"] for r in await client.search("a")] == [WHALES]
        await client.ingest(keys, semantic_types=["architecture_docs"])
        assert len(await client.search("a")) == 2


@pytest.mark.parametrize("reliability", ["50", "-0.5", "nan", "high"])
def test_a_reliability_outside_the_range_is_a_failure(
    team_mind: TeamMind, notes: Path, reliability: str
) -> None:
    # Given a note
    (notes / "keys.md").write_text(KEYS)

    # When it is ingested with a reliability that can't be used
    done = team_mind.run("ingest", str(notes), f"--reliability={reliability}")

    # Then the command says so before it starts
    assert done.returncode != 0
    assert "argument --reliability" in done.stderr
    assert "Ingesting" not in done.stderr


def test_nothing_to_ingest_is_a_failure(team_mind: TeamMind, notes: Path) -> None:
    # Given a path that does not exist
    # When it is ingested
    done = team_mind.run("ingest", str(notes / "missing.md"))

    # Then the command fails and names it
    assert done.returncode != 0
    assert "missing.md" in done.stderr


@pytest.mark.parametrize(
    "missing",
    [
        "missing.md",
        "file:///missing.md",
        "file://",
        "file:my%20keys.md",
        "file://[bad",
        "file:///a%00b.md",
        f"{'long' * 100}.md",
        "circle",
        f"http://example.invalid/{'long' * 100}.md",
    ],
)
async def test_a_missing_file_next_to_a_good_one_is_a_failure(
    team_mind: TeamMind, notes: Path, missing: str
) -> None:
    # Given a file, named by its address, and a link that leads to itself
    (notes / "my keys.md").write_text(KEYS)
    if missing == "circle":
        missing = str(notes / "circle")
        os.symlink(missing, missing)

    # When it is ingested together with one that can't be read
    done = team_mind.run("ingest", missing, (notes / "my keys.md").as_uri())

    # Then the file is stored, and the command names the other one and fails
    assert await stored_chunks(team_mind) == {KEYS}
    assert missing in done.stderr
    assert done.returncode == 1


async def test_an_unreadable_file_costs_a_folder_only_that_file(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a folder with a file, and a link to a name that no file can have
    (notes / "keys.md").write_text(KEYS)
    (notes / "broken.md").symlink_to("long" * 100)

    # When the folder is ingested
    done = team_mind.run("ingest", str(notes))

    # Then the file is stored, and the command names the link and fails
    assert await stored_chunks(team_mind) == {KEYS}
    assert "broken.md" in done.stderr
    assert done.returncode == 1

    # And a link that is left out is no failure
    assert team_mind.run("ingest", str(notes), "--exclude", "broken.md").returncode == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every folder")
async def test_a_subfolder_that_cannot_be_listed_is_named(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a folder with a file, and a subfolder that the command may not list
    (notes / "keys.md").write_text(KEYS)
    (notes / "locked").mkdir(mode=0)

    # When the folder is ingested
    done = team_mind.run("ingest", str(notes))

    # Then the file is stored, and the command names the subfolder and fails
    assert await stored_chunks(team_mind) == {KEYS}
    assert "locked" in done.stderr
    assert done.returncode == 1

    # And a subfolder that is left out is no failure
    assert team_mind.run("ingest", str(notes), "--exclude", "locked").returncode == 0
    assert team_mind.run("ingest", str(notes), "--no-recursive").returncode == 0


async def test_an_address_that_cannot_be_used_is_named(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a good file and an address that is not well formed
    (notes / "keys.md").write_text(KEYS)

    # When both are ingested
    done = team_mind.run("ingest", "http://[bad", str(notes / "keys.md"))

    # Then the file is stored, and the command names the address and fails
    assert await stored_chunks(team_mind) == {KEYS}
    assert "http://[bad" in done.stderr
    assert done.returncode == 1


def test_data_stays_in_the_chosen_folder(
    team_mind: TeamMind, notes: Path, isolated_home: Path
) -> None:
    # Given a data folder chosen with --db-path
    (notes / "keys.md").write_text(KEYS)

    # When something is ingested
    team_mind.run("ingest", str(notes))

    # Then it is saved there and the home folder is left alone
    assert (team_mind.data_dir / "tenants" / "default" / "data.sqlite").is_file()
    assert list(isolated_home.iterdir()) == []


async def test_two_databases_in_one_folder_stay_separate(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given two database files in the same folder
    (notes / "keys.md").write_text(KEYS)
    other = replace(team_mind, db_name="other.sqlite")

    # When something is ingested into the first
    team_mind.run("ingest", str(notes))

    # Then the second does not have it
    assert await stored_chunks(other) == set()


@pytest.mark.parametrize("already_there", [None, "folder", "file"])
def test_data_from_an_older_version_is_pointed_out(
    team_mind: TeamMind, notes: Path, already_there: str | None
) -> None:
    # Given data that is directly in the folder, where older versions put it
    # for every file name
    (notes / "keys.md").write_text(KEYS)
    team_mind.run("ingest", str(notes))

    # When another name is used, for which there may be a folder or file already
    other = replace(team_mind, db_name="my notes")
    if already_there == "folder":
        (team_mind.data_dir / "my notes").mkdir()
    if already_there == "file":
        (team_mind.data_dir / "my notes").write_text("")
    done = other.run("ingest", str(notes))

    # Then the command says how to open the data
    assert f"--db-path {team_mind.data_dir / 'database.sqlite'}" in done.stderr


def test_a_database_that_exists_opens_without_a_notice(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given two databases in one folder
    (notes / "keys.md").write_text(KEYS)
    other = replace(team_mind, db_name="other")
    for each in (team_mind, other):
        each.run("ingest", str(notes))

    # When they are used again
    # Then neither speaks of a new database
    for each in (team_mind, other):
        assert "new database" not in each.run("ingest", str(notes)).stderr


def test_a_file_that_is_no_database_is_refused(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a file
    (notes / "keys.md").write_text(KEYS)

    # When it is given as the database
    other = replace(team_mind, data_dir=notes, db_name="keys.md")
    done = other.run("ingest", str(notes))

    # Then the command refuses it and leaves it as it was
    assert done.returncode != 0
    assert "keys.md is a file" in done.stderr
    assert "earlier data" not in done.stderr
    assert (notes / "keys.md").read_text() == KEYS


@pytest.mark.parametrize("name", ["my notes.md", "café.md"])
async def test_ordinary_file_names_work(
    team_mind: TeamMind, notes: Path, name: str
) -> None:
    # Given a file whose name has a space or an accent
    (notes / name).write_text(KEYS)

    # When it is ingested
    done = team_mind.run("ingest", str(notes / name))

    # Then it is stored
    assert done.returncode == 0
    assert await stored_chunks(team_mind) == {KEYS}


async def test_a_file_is_stored_once_whichever_way_it_is_reached(
    team_mind: TeamMind, notes: Path, tmp_path: Path
) -> None:
    # Given a file, a linked folder that leads to it, and a link to the file itself
    (notes / "keys.md").write_text(KEYS)
    folder, link = tmp_path / "linked", tmp_path / "link.md"
    folder.symlink_to(notes)
    link.symlink_to(notes / "keys.md")

    # When the command and the server ingest it by every path
    paths = [notes / "keys.md", folder / "keys.md", notes / ".." / notes.name, folder]
    for path in [*paths, link]:
        assert team_mind.run("ingest", str(path)).returncode == 0
    async with team_mind.server() as client:
        await client.ingest(*paths, link)
        found = await client.search(KEYS)

    # Then there is one document for the file, and one for the link with its own name
    addresses = {result["uri"].partition("#")[0] for result in found}
    assert len(found) == 2
    assert addresses == {(notes / "keys.md").as_uri(), link.as_uri()}


async def test_a_link_without_an_extension_stands_for_its_file(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a link whose name doesn't tell how to read the file
    (notes / "2026-12-26.md").write_text(KEYS)
    (notes / "latest").symlink_to("2026-12-26.md")

    # When the link itself is ingested
    done = team_mind.run("ingest", str(notes / "latest"))

    # Then the file is stored under its own address
    assert done.returncode == 0, done.stderr
    async with team_mind.server() as client:
        found = await client.search(KEYS)
    addresses = {result["uri"].partition("#")[0] for result in found}
    assert addresses == {(notes / "2026-12-26.md").as_uri()}


async def test_a_link_does_not_bring_in_an_excluded_file(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a link to a file in a folder that is to be left out
    (notes / "archive").mkdir()
    (notes / "archive" / "whales.md").write_text(WHALES)
    (notes / "current").symlink_to("archive/whales.md")
    (notes / "keys.md").write_text(KEYS)

    # When the folder is ingested without it
    done = team_mind.run("ingest", str(notes), "--exclude", "archive")

    # Then the file isn't stored
    assert done.returncode == 0, done.stderr
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.parametrize(
    "pattern", ["draft-*", "sea", "sea/*/*.md", "sea/deep", "sea/deep/", "./sea"]
)
async def test_excluded_files_are_left_out(
    team_mind: TeamMind, notes: Path, pattern: str
) -> None:
    # Given two files, one of them in a subfolder
    (notes / "keys.md").write_text(KEYS)
    (notes / "sea" / "deep").mkdir(parents=True)
    (notes / "sea" / "deep" / "draft-whales.md").write_text(WHALES)

    # When one of them is excluded by a pattern
    done = team_mind.run("ingest", str(notes), "--exclude", pattern)

    # Then only the other is stored
    assert done.returncode == 0, done.stderr
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.parametrize("pattern", ["a*.md", "archive/*.md", "deep/plan.md"])
async def test_a_star_stays_within_one_folder(
    team_mind: TeamMind, notes: Path, pattern: str
) -> None:
    # Given a file deep in a folder whose name starts like the pattern
    (notes / "archive" / "deep").mkdir(parents=True)
    (notes / "archive" / "deep" / "plan.md").write_text(KEYS)

    # When a pattern matches only part of its path
    team_mind.run("ingest", str(notes), "--exclude", pattern)

    # Then the file is stored
    assert await stored_chunks(team_mind) == {KEYS}


async def test_the_current_folder_is_not_excluded_by_its_name(
    team_mind: TeamMind, notes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a file in the current folder
    (notes / "keys.md").write_text(KEYS)
    monkeypatch.chdir(notes)

    # When that folder is ingested as ".", with a pattern that matches its name
    team_mind.run("ingest", ".", "--exclude", notes.name)

    # Then the file is stored
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.parametrize("pattern", ["", ".", "..", "/", "**/keys.md"])
def test_an_exclusion_that_could_not_work_is_refused(
    team_mind: TeamMind, notes: Path, pattern: str
) -> None:
    # Given a folder with a file
    (notes / "keys.md").write_text(KEYS)

    # When the pattern names no file or folder, or has a sign with no meaning here
    done = team_mind.run("ingest", str(notes), "--exclude", pattern)

    # Then the command says so and stores nothing
    assert done.returncode != 0
    assert "argument --exclude" in done.stderr


async def test_what_is_named_can_be_excluded_too(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given two files, one behind a link, and a folder with a third
    (notes / "keys.md").write_text(KEYS)
    (notes / "whales.md").write_text(WHALES)
    (notes / "draft.md").symlink_to(notes / "whales.md")
    (notes / "archive").mkdir()
    (notes / "archive" / "old.md").write_text("Old")

    # When they are named, as a shell does for "notes/*", with two patterns
    targets = [str(notes / name) for name in ("keys.md", "draft.md", "archive")]
    exclude = ("--exclude", "draft*", "--exclude", "archive")
    done = team_mind.run("ingest", *targets, *exclude)

    # Then only what matches neither is stored
    assert done.returncode == 0, done.stderr
    assert await stored_chunks(team_mind) == {KEYS}


async def test_recursion_can_be_turned_off(team_mind: TeamMind, notes: Path) -> None:
    # Given a folder with a file, and a subfolder with another
    (notes / "keys.md").write_text(KEYS)
    (notes / "sea").mkdir()
    (notes / "sea" / "whales.md").write_text(WHALES)

    # When it is ingested with recursion off
    done = team_mind.run("ingest", str(notes), "--no-recursive")

    # Then only the folder's own file is stored
    assert done.returncode == 0, done.stderr
    assert await stored_chunks(team_mind) == {KEYS}


async def test_web_page_is_stored(
    team_mind: TeamMind, website: tuple[Path, str]
) -> None:
    # Given a page on a web server
    folder, address = website
    (folder / "keys.md").write_text(KEYS)

    # When its address is ingested
    team_mind.run("ingest", f"{address}/keys.md")

    # Then it is stored
    assert await stored_chunks(team_mind) == {KEYS}


async def test_plugins_added_through_the_server_take_part(
    team_mind: TeamMind, notes: Path, tmp_path: Path
) -> None:
    # Given an observer that was added through the server
    log = tmp_path / "events.jsonl"
    log.touch()
    async with team_mind.server() as client:
        await client.add_plugin("EventLog", config={"path": str(log)})

    # When the command line ingests a file
    (notes / "keys.md").write_text(KEYS)
    team_mind.run("ingest", str(notes))

    # Then the observer hears about it
    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert "markdown_chunk" in [event["record_type"] for event in events]


async def test_a_plugin_that_is_gone_does_not_stop_the_command(
    team_mind: TeamMind, notes: Path, tmp_path: Path
) -> None:
    # Given an added plugin whose code can't be found any more
    async with team_mind.server() as client:
        await client.add_plugin("EventLog", config={"path": str(tmp_path / "log")})
    source, _ = team_mind.env["PYTHONPATH"].split(os.pathsep)
    gone = replace(team_mind, env={**team_mind.env, "PYTHONPATH": source})

    # When the command line ingests a file
    (notes / "keys.md").write_text(KEYS)
    done = gone.run("ingest", str(notes))

    # Then it names the plugin and stores the file
    assert "Failed to load plugin 'event_log'" in done.stderr
    assert await stored_chunks(gone) == {KEYS}


@pytest.mark.parametrize(
    ("options", "score"), [(["--reliability", "0.8"], 0.8), ([], 0.0)]
)
async def test_the_stated_reliability_is_the_starting_score(
    team_mind: TeamMind, notes: Path, options: list[str], score: float
) -> None:
    # Given a note
    (notes / "keys.md").write_text(KEYS)

    # When it is ingested with a reliability, or without one
    team_mind.run("ingest", str(notes), *options)

    # Then that is its score
    async with team_mind.server() as client:
        [found] = await client.search("keys")
    assert found["usage_score"] == score


@pytest.mark.parametrize(
    "types",
    [["contracts", "recipes"], ["recipes", "contracts"], ["contracts"], []],
)
async def test_the_stated_semantic_types_choose_the_plugins(
    team_mind: TeamMind, notes: Path, types: list[str]
) -> None:
    # Given a note, and a plugin that handles recipes only
    (notes / "keys.md").write_text(KEYS)
    async with team_mind.server() as client:
        await client.add_plugin("FileNames", semantic_types=["recipes"])

    # When the note is ingested with several semantic types, one, or none
    options = [part for each in types for part in ("--semantic-type", each)]
    team_mind.run("ingest", str(notes), *options)

    # Then the plugin saw it only if one of them was recipes
    async with team_mind.server() as client:
        found = await client.search("keys", plugins=["file_names"])
    assert len(found) == ("recipes" in types)
