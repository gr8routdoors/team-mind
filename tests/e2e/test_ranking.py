"""How feedback, starting scores, age and hiding change what comes back.

Roadmap items: usage-based ranking, information decay, tombstoning, reliability
seeding, document lifecycle.
"""

from pathlib import Path
from typing import Any

import pytest
from installation import JsonObject, TeamMind


def entry(number: int, **extra: Any) -> JsonObject:
    """A structured journal entry."""
    return {
        "record_type": "journal_entry",
        "uri": f"journal://{number}",
        "payload": {"text": f"Entry {number}"},
        **extra,
    }


def texts(records: list[JsonObject]) -> list[str]:
    """The text of each result, in order."""
    return [r["metadata"].get("chunk") or r["metadata"]["text"] for r in records]


async def test_feedback_is_averaged_and_moves_a_result_up(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given two notes, of which a search prefers the first
    (notes / "a.md").write_text("Alpha")
    (notes / "b.md").write_text("Beta")
    async with team_mind.server() as client:
        await client.ingest(notes)
        [first, second] = await client.search("Alpha")
        assert texts([first, second]) == ["Alpha", "Beta"]

        # When the second is rated 5 and then 3
        await client.rate(second, 5)
        rated = await client.rate(second, 3)

        # Then its score is the average, and it leads the records by score
        assert (rated["usage_score"], rated["signal_count"]) == (4, 2)
        [best, *_] = await client.by_score()
        assert best["id"] == second["id"]


async def test_feedback_outside_the_scale_is_refused(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given an ingested note
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.ingest(notes)
        [record] = await client.search("Alpha")

        # When it is rated beyond the scale
        reply = await client.call(
            "provide_feedback", doc_id=record["id"], signal=6, tenant_id="default"
        )

        # Then the rating is refused
        assert reply.is_error
        assert "-5 to +5" in reply.text


async def test_a_hidden_result_stays_away_until_it_is_shown_again(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given an ingested note
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.ingest(notes)
        [record] = await client.search("Alpha")

        # When it is hidden, then a search does not return it
        await client.rate(record, 0, tombstone=True)
        assert await client.search("Alpha") == []

        # And when it is shown again, then a search returns it
        await client.rate(record, 0, tombstone=False)
        assert texts(await client.search("Alpha")) == ["Alpha"]


async def test_hiding_the_best_matches_brings_up_the_next_ones(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given ten notes, with the best five matches for a search hidden
    for number in range(10):
        (notes / f"{number}.md").write_text(f"Note {number}")
    async with team_mind.server() as client:
        await client.ingest(notes)
        everything = await client.search("Note 0", limit=10)
        for record in everything[:5]:
            await client.rate(record, 0, tombstone=True)

        # When the search asks for five again
        found = await client.search("Note 0", limit=5)

        # Then it returns the next five
        assert texts(found) == texts(everything[5:])


async def test_a_filtered_search_reaches_every_matching_record(
    team_mind: TeamMind,
) -> None:
    # Given one happy entry among many others that are closer to the search
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        records = [entry(number) for number in range(60)]
        await client.call("submit_structured", records=records)
        ranked = await client.search("Entry 0", limit=60)
        last = ranked[-1]
        happy = {**last["metadata"], "mood": "happy"}
        await client.call(
            "submit_structured",
            records=[
                {
                    "record_type": "journal_entry",
                    "uri": last["uri"],
                    "payload": happy,
                }
            ],
        )

        # When happy entries are searched for
        reply = await client.call(
            "retrieve_documents",
            query_text="Entry 0",
            metadata_filters={"mood": "happy"},
        )

        # Then it is found
        assert [record["uri"] for record in reply.data] == [last["uri"]]


async def test_a_starting_score_ranks_a_source_higher(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given one source marked reliable and one that is not
    (notes / "rumour.md").write_text("Rumour")
    (notes / "manual.md").write_text("Manual")
    async with team_mind.server() as client:
        await client.ingest(notes / "rumour.md")
        await client.ingest(notes / "manual.md", reliability_hint=0.9)

        # When records are retrieved by score
        [best, *_] = await client.by_score()

        # Then the reliable one comes first
        assert texts([best]) == ["Manual"]
        assert best["usage_score"] == pytest.approx(0.9)


async def test_a_plugin_can_declare_the_starting_score(team_mind: TeamMind) -> None:
    # Given a plugin whose records start at 0.6
    async with team_mind.server() as client:
        await client.add_plugin("Journal", config={"default_reliability": 0.6})

        # When one record comes with its own hint and one without
        await client.call(
            "submit_structured", records=[entry(1), entry(2, reliability_hint=0.8)]
        )

        # Then the hint wins, and the other gets the declared score
        scores = {r["uri"]: r["usage_score"] for r in await client.by_score()}
        assert scores == pytest.approx({"journal://1": 0.6, "journal://2": 0.8})


@pytest.mark.parametrize("signal", [-2, 0, 3])
async def test_a_starting_score_still_counts_after_feedback(
    team_mind: TeamMind, notes: Path, signal: int
) -> None:
    # Given a reliable source and an unknown one
    (notes / "rumour.md").write_text("Rumour")
    (notes / "manual.md").write_text("Manual")
    async with team_mind.server() as client:
        await client.ingest(notes / "rumour.md")
        await client.ingest(notes / "manual.md", reliability_hint=1.0)

        # When both get the same feedback
        for record in await client.search("Manual"):
            await client.rate(record, signal)

        # Then the reliable one still ranks higher
        [best, other] = await client.by_score()
        assert texts([best, other]) == ["Manual", "Rumour"]
        assert best["usage_score"] > other["usage_score"]


async def test_a_starting_score_outside_the_range_is_refused(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a note
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        # When it is ingested with a hint far above 1.0
        refused = await client.ingest(notes, reliability_hint=50)

        # Then the call fails and says why, and nothing is stored
        assert refused.is_error
        assert "maximum of 1.0" in refused.text
        assert await client.by_score() == []


async def test_an_old_record_fades_when_its_plugin_declares_decay(
    team_mind: TeamMind,
) -> None:
    # Given two entries that lose half their weight every 30 days
    async with team_mind.server() as client:
        await client.add_plugin("Journal", config={"half_life_days": 30})
        await client.call("submit_structured", records=[entry(1), entry(2)])
        [first] = await client.by_score(limit=1)
        [second] = [r for r in await client.by_score() if r["id"] != first["id"]]
        await client.rate(first, 5)
        await client.rate(second, 3)
        assert [r["id"] for r in await client.by_score()] == [first["id"], second["id"]]

        # When 60 days pass for the higher rated one
        team_mind.let_days_pass(60, first)

        # Then the other one overtakes it
        assert [r["id"] for r in await client.by_score()] == [second["id"], first["id"]]


async def test_feedback_survives_an_edit(team_mind: TeamMind, notes: Path) -> None:
    # Given a rated note
    page = notes / "keys.md"
    page.write_text("Rotate the signing keys every quarter.")
    async with team_mind.server() as client:
        await client.ingest(page)
        [record] = await client.search("keys")
        await client.rate(record, 4)

        # When its text is edited and it is ingested again
        page.write_text("Rotate the signing keys every month.")
        await client.ingest(page)

        # Then it keeps its score
        [edited] = await client.search("keys")
        assert edited["usage_score"] == 4


async def test_hidden_text_stays_hidden_after_an_edit(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a hidden note
    page = notes / "keys.md"
    page.write_text("Rotate the signing keys every quarter.")
    async with team_mind.server() as client:
        await client.ingest(page)
        [record] = await client.search("keys")
        await client.rate(record, 0, tombstone=True)

        # When its text is edited and it is ingested again
        page.write_text("Rotate the signing keys every month.")
        await client.ingest(page)

        # Then it stays hidden
        assert await client.search("keys") == []


async def test_feedback_stays_with_its_paragraph(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a page with a rated and a hidden paragraph
    page = notes / "page.md"
    rotate = "Rotate the signing keys every quarter."
    lunch = "The office lunch is on Friday."
    page.write_text(f"{rotate}\n\n{lunch}")
    async with team_mind.server() as client:
        await client.ingest(page)
        ids = {r["metadata"]["chunk"]: r for r in await client.search("page")}
        await client.rate(ids[rotate], 4)
        await client.rate(ids[lunch], 0, tombstone=True)

        # When a paragraph is added on top and the other two trade places
        page.write_text(f"Welcome to the handbook.\n\n{lunch}\n\n{rotate}")
        await client.ingest(page)

        # Then the rating and the hiding went along, and the new one has neither
        found = {
            r["metadata"]["chunk"]: r["usage_score"] for r in await client.by_score()
        }
        assert found == {rotate: 4, "Welcome to the handbook.": 0}


async def test_the_reasons_for_feedback_can_be_read_later(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a page with a rated and a hidden paragraph
    page = notes / "my page.md"
    rotate = "Rotate the signing keys every quarter."
    lunch = "The office lunch is on Friday."
    page.write_text(f"{rotate}\n\n{lunch}")
    async with team_mind.server() as client:
        await client.ingest(page)
        found = {r["metadata"]["chunk"]: r for r in await client.search("page")}
        await client.rate(found[rotate], 4, reason="Matches the policy")
        await client.rate(found[lunch], 0, tombstone=True, reason="Not our office")

    # When the hidden one is removed, the other moves down, and the server restarts
    page.write_text(f"Welcome to the handbook.\n\n{rotate}")
    async with team_mind.server() as client:
        await client.ingest(page)
        kept = await client.feedback_on(page.as_uri())
        [moved] = [r for r in await client.by_score() if r["usage_score"] == 4]
        by_paragraph = await client.feedback_on(moved["uri"])
        by_plain_path = await client.feedback_on(f"file://{page}")

    # Then both reasons are there, and the first one is about the moved paragraph
    assert [entry["reason"] for entry in kept] == [
        "Not our office",
        "Matches the policy",
    ]
    assert kept[1]["doc_id"] == moved["id"] != found[rotate]["id"]
    assert by_paragraph == by_plain_path == kept


async def test_only_searchable_pieces_are_ranked_by_score(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given an ingested note
    (notes / "a.md").write_text("Alpha\n\nBeta")
    async with team_mind.server() as client:
        await client.ingest(notes)

        # When records are retrieved by score
        found = await client.by_score()

        # Then only the paragraphs come back, not the document that holds them
        assert {r["record_type"] for r in found} == {"markdown_chunk"}


async def test_the_default_number_of_results_is_the_stated_one(
    team_mind: TeamMind,
) -> None:
    # Given twelve records
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        await client.call(
            "submit_structured", records=[entry(number) for number in range(12)]
        )

        # When no limit is given
        # Then each tool returns as many as its description says
        assert len(await client.by_score()) == 10
        assert len(await client.search("Entry")) == 5
