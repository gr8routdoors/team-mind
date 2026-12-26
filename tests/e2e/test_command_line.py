"""Using the ``team-mind-mcp`` command line.

Roadmap items: bundle ingestion pipeline, embedded storage engine, plugin
lifecycle management.
"""

import json
import os
from dataclasses import replace

import pytest
from known_gaps import known_gap

KEYS = "Rotate the signing keys every quarter."
WHALES = "Blue whales sing at very low frequencies."


async def stored_chunks(team_mind) -> set[str]:
    """Every paragraph the server can see."""
    async with team_mind.server() as client:
        found = await client.search("anything", limit=100)
    return {record["metadata"]["chunk"] for record in found}


@pytest.mark.asyncio
async def test_ingested_folder_is_searchable_from_the_server(team_mind, notes):
    # Given a folder with a subfolder
    (notes / "keys.md").write_text(KEYS)
    (notes / "sea").mkdir()
    (notes / "sea" / "whales.md").write_text(WHALES)

    # When the command line ingests it
    done = team_mind.run("ingest", str(notes))

    # Then it succeeds, and the server finds both files
    assert done.returncode == 0, done.stderr
    assert await stored_chunks(team_mind) == {KEYS, WHALES}


@pytest.mark.parametrize("reliability", ["50", "-0.5", "nan", "high"])
def test_a_reliability_outside_the_range_is_a_failure(team_mind, notes, reliability):
    # Given a note
    (notes / "keys.md").write_text(KEYS)

    # When it is ingested with a reliability that can't be used
    done = team_mind.run("ingest", str(notes), f"--reliability={reliability}")

    # Then the command says so before it starts
    assert done.returncode != 0
    assert "argument --reliability" in done.stderr
    assert "Ingesting" not in done.stderr


def test_nothing_to_ingest_is_a_failure(team_mind, notes):
    # Given a path that does not exist
    # When it is ingested
    done = team_mind.run("ingest", str(notes / "missing.md"))

    # Then the command fails and names it
    assert done.returncode != 0
    assert "missing.md" in done.stderr


@pytest.mark.asyncio
async def test_an_address_that_cannot_be_used_is_named(team_mind, notes):
    # Given a good file and an address that is not well formed
    (notes / "keys.md").write_text(KEYS)

    # When both are ingested
    done = team_mind.run("ingest", "http://[bad", str(notes / "keys.md"))

    # Then the file is stored, and the command names the address and fails
    assert await stored_chunks(team_mind) == {KEYS}
    assert "http://[bad" in done.stderr
    assert done.returncode == 1


@pytest.mark.asyncio
async def test_data_stays_in_the_chosen_folder(team_mind, notes, isolated_home):
    # Given a data folder chosen with --db-path
    (notes / "keys.md").write_text(KEYS)

    # When something is ingested
    team_mind.run("ingest", str(notes))

    # Then it is saved there and the home folder is left alone
    assert (team_mind.data_dir / "tenants" / "default" / "data.sqlite").is_file()
    assert list(isolated_home.iterdir()) == []


@known_gap("only the folder in --db-path counts, and the file name is ignored")
@pytest.mark.asyncio
async def test_two_databases_in_one_folder_stay_separate(team_mind, notes):
    # Given two database files in the same folder
    (notes / "keys.md").write_text(KEYS)
    other = replace(team_mind, db_name="other.sqlite")

    # When something is ingested into the first
    team_mind.run("ingest", str(notes))

    # Then the second does not have it
    assert await stored_chunks(other) == set()


@pytest.mark.parametrize("name", ["my notes.md", "café.md"])
@pytest.mark.asyncio
async def test_ordinary_file_names_work(team_mind, notes, name):
    # Given a file whose name has a space or an accent
    (notes / name).write_text(KEYS)

    # When it is ingested
    done = team_mind.run("ingest", str(notes / name))

    # Then it is stored
    assert done.returncode == 0
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.parametrize(
    "pattern", ["draft-*", "sea", "sea/*/*.md", "sea/deep", "sea/deep/", "./sea"]
)
@pytest.mark.asyncio
async def test_excluded_files_are_left_out(team_mind, notes, pattern):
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
@pytest.mark.asyncio
async def test_a_star_stays_within_one_folder(team_mind, notes, pattern):
    # Given a file deep in a folder whose name starts like the pattern
    (notes / "archive" / "deep").mkdir(parents=True)
    (notes / "archive" / "deep" / "plan.md").write_text(KEYS)

    # When a pattern matches only part of its path
    team_mind.run("ingest", str(notes), "--exclude", pattern)

    # Then the file is stored
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.asyncio
async def test_the_current_folder_is_not_excluded_by_its_name(
    team_mind, notes, monkeypatch
):
    # Given a file in the current folder
    (notes / "keys.md").write_text(KEYS)
    monkeypatch.chdir(notes)

    # When that folder is ingested as ".", with a pattern that matches its name
    team_mind.run("ingest", ".", "--exclude", notes.name)

    # Then the file is stored
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.parametrize("pattern", ["", ".", "..", "/", "**/keys.md"])
def test_an_exclusion_that_could_not_work_is_refused(team_mind, notes, pattern):
    # Given a folder with a file
    (notes / "keys.md").write_text(KEYS)

    # When the pattern names no file or folder, or has a sign with no meaning here
    done = team_mind.run("ingest", str(notes), "--exclude", pattern)

    # Then the command says so and stores nothing
    assert done.returncode != 0
    assert "argument --exclude" in done.stderr


@pytest.mark.asyncio
async def test_what_is_named_can_be_excluded_too(team_mind, notes):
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


@pytest.mark.asyncio
async def test_recursion_can_be_turned_off(team_mind, notes):
    # Given a folder with a file, and a subfolder with another
    (notes / "keys.md").write_text(KEYS)
    (notes / "sea").mkdir()
    (notes / "sea" / "whales.md").write_text(WHALES)

    # When it is ingested with recursion off
    done = team_mind.run("ingest", str(notes), "--no-recursive")

    # Then only the folder's own file is stored
    assert done.returncode == 0, done.stderr
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.asyncio
async def test_web_page_is_stored(team_mind, website):
    # Given a page on a web server
    folder, address = website
    (folder / "keys.md").write_text(KEYS)

    # When its address is ingested
    team_mind.run("ingest", f"{address}/keys.md")

    # Then it is stored
    assert await stored_chunks(team_mind) == {KEYS}


@pytest.mark.asyncio
async def test_plugins_added_through_the_server_take_part(team_mind, notes, tmp_path):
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


@pytest.mark.asyncio
async def test_a_plugin_that_is_gone_does_not_stop_the_command(
    team_mind, notes, tmp_path
):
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
