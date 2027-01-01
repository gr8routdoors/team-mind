"""Finding records by what they mean, and rebuilding the index that this needs.

Roadmap items: central knowledge gateway, embedded storage engine, markdown
processor.
"""

from dataclasses import replace
from pathlib import Path

import pytest
from installation import TeamMind

KEYS = "Rotate the signing keys every quarter."


@pytest.fixture
def with_real_model(team_mind: TeamMind) -> TeamMind:
    """An installation that searches as it does for people, not with the small model.

    The model is downloaded if it isn't on this computer yet (about 440 MB).
    """
    env = {k: v for k, v in team_mind.env.items() if k != "TEAM_MIND_MODEL_DIR"}
    return replace(team_mind, env=env)


async def test_reworded_questions_find_the_right_document(
    with_real_model: TeamMind, notes: Path
) -> None:
    # Given notes on eight different subjects, and a reworded question for some
    subjects = {
        "keys": KEYS,
        "whales": "Blue whales sing at very low frequencies.",
        "bread": "Let the sourdough rise overnight before baking it.",
        "leave": "Staff get twenty-five days of paid vacation a year.",
        "outage": "The website went down because the database disk was full.",
        "tax": "Send the quarterly tax return before the end of April.",
        "garden": "Water the tomato plants early in the morning.",
        "travel": "Book flights at least three weeks before the trip.",
    }
    questions = {
        "How much holiday do employees receive?": "leave",
        "Why was our site offline?": "outage",
        "How often should we replace cryptographic secrets?": "keys",
        "What sounds do large sea mammals make?": "whales",
    }
    for name, text in subjects.items():
        (notes / f"{name}.md").write_text(text)

    async with with_real_model.server() as client:
        await client.ingest(notes)

        # When each question is asked
        # Then the right note is among the first three
        for question, subject in questions.items():
            top = await client.search(question, limit=3)
            assert subjects[subject] in [r["metadata"]["chunk"] for r in top], question


async def test_an_older_database_can_be_searched_after_a_rebuild(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given rated records of two plugins, stored before search went by meaning
    (notes / "keys.md").write_text(KEYS)
    journal = {
        "uri": "journal://1",
        "record_type": "journal_entry",
        "payload": {"text": "Planted tomatoes."},
    }
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        await client.ingest(notes)
        await client.call("submit_structured", records=[journal])
        for record in await client.search(KEYS):
            await client.rate(record, 4)
        before = {r["uri"]: r for r in await client.by_score()}
    team_mind.undo_the_search_update()

    # When someone searches
    async with team_mind.server() as client:
        reply = await client.call("semantic_search", query=KEYS)

        # Then they learn what to do, and can still list records by score
        assert reply.is_error
        assert "team-mind-mcp reindex" in reply.text
        assert {r["uri"] for r in await client.by_score()} == set(before)

    # When they do it
    done = team_mind.run("reindex")

    # Then both records are rebuilt
    assert done.returncode == 0, done.stderr
    assert "Records rebuilt: 2." in done.stderr

    # And each is the best match for its own text, with its id and rating kept
    async with team_mind.server() as client:
        for text in (KEYS, "Planted tomatoes."):
            best = (await client.search(text))[0]
            assert text in best["metadata"].values()
            assert best["id"] == before[best["uri"]]["id"]
            assert best["usage_score"] == 4


async def test_a_rebuild_without_the_model_says_what_is_missing(
    team_mind: TeamMind, notes: Path, tmp_path: Path
) -> None:
    # Given an older database on a computer that has no copy of the model
    (notes / "keys.md").write_text(KEYS)
    assert team_mind.run("ingest", str(notes)).returncode == 0
    team_mind.undo_the_search_update()
    env = {**team_mind.env, "TEAM_MIND_MODEL_DIR": str(tmp_path / "nowhere")}

    # When the index is rebuilt
    done = replace(team_mind, env=env).run("reindex")

    # Then the command says what is missing, and the server still asks for it
    assert done.returncode == 1
    assert "TEAM_MIND_MODEL_DIR" in done.stderr
    assert "Traceback" not in done.stderr
    async with team_mind.server() as client:
        assert (await client.call("semantic_search", query=KEYS)).is_error


async def test_a_rebuild_names_the_records_that_it_cannot_do(
    team_mind: TeamMind,
) -> None:
    # Given an older record of a plugin that has been removed
    record = {
        "uri": "journal://1",
        "record_type": "journal_entry",
        "payload": {"text": "Planted tomatoes."},
    }
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        await client.call("submit_structured", records=[record])
        await client.call("unregister_plugin", plugin_name="journal")
    team_mind.undo_the_search_update()

    # When the index is rebuilt
    done = team_mind.run("reindex")

    # Then the record's type is named
    assert done.returncode == 0, done.stderr
    assert "Records rebuilt: 0." in done.stderr
    assert "1 of the type journal:journal_entry" in done.stderr
