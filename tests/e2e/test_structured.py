"""Sending finished records in, checked against their type's schema.

Roadmap item: structured ingestion contracts.
"""

import json
from pathlib import Path

from installation import JsonObject, TeamMind


def entry(uri: str, text: object = "Today") -> JsonObject:
    """A journal record; any text that is not a string breaks its schema."""
    return {"record_type": "journal_entry", "uri": uri, "payload": {"text": text}}


async def test_a_record_is_stored_found_and_read_back_whole(
    team_mind: TeamMind,
) -> None:
    # Given a plugin that declares the record type
    async with team_mind.server() as client:
        await client.add_plugin("Journal")

        # When a record is sent in
        record = entry("journal://1")
        [result] = (await client.call("submit_structured", records=[record])).data

        # Then it is stored, found, and reads back as it was sent
        assert result["status"] == "written"
        [found] = await client.search("Today")
        assert found["metadata"] == record["payload"]
        whole = (await client.call("get_full_document", uri="journal://1")).data
        assert whole["parent"]["metadata"] == record["payload"]


async def test_sending_a_record_again_updates_it(team_mind: TeamMind) -> None:
    # Given a stored record that someone has rated
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        await client.call("submit_structured", records=[entry("journal://1")])
        [before] = await client.search("Today")
        await client.rate(before, 4)

        # When a new version is sent in under the same address
        await client.call("submit_structured", records=[entry("journal://1", "Later")])

        # Then the same record holds the new text and keeps its rating
        [after] = await client.search("Later")
        assert after["metadata"] == {"text": "Later"}
        assert (after["id"], after["usage_score"]) == (before["id"], 4)


async def test_an_invalid_record_does_not_stop_the_others(team_mind: TeamMind) -> None:
    # Given one valid record and one that breaks the schema
    async with team_mind.server() as client:
        await client.add_plugin("Journal")

        # When both are sent in together
        records = [entry("journal://bad", text=7), entry("journal://good")]
        [bad, good] = (await client.call("submit_structured", records=records)).data

        # Then only the valid one is stored, and the other says why it was not
        assert (bad["status"], good["status"]) == ("error", "written")
        assert "text" in bad["errors"][0]
        assert [r["uri"] for r in await client.search("Today")] == ["journal://good"]


async def test_a_record_with_no_address_does_not_stop_the_others(
    team_mind: TeamMind,
) -> None:
    # Given one complete record, one with no address, and one that is plain text
    nameless = {"record_type": "journal_entry", "payload": {"text": "Lost"}}
    async with team_mind.server() as client:
        await client.add_plugin("Journal")

        # When they are sent in together
        records = [nameless, entry("journal://good"), "Today"]
        reply = await client.call("submit_structured", records=records)

        # Then the complete one is stored, and the others say why they were not
        statuses = [result["status"] for result in reply.data]
        assert statuses == ["error", "written", "error"]
        assert "uri" in reply.data[0]["errors"][0]
        assert "not of type 'object'" in reply.data[2]["errors"][0]
        assert [r["uri"] for r in await client.search("Today")] == ["journal://good"]


async def test_a_record_about_a_file_has_one_address(
    team_mind: TeamMind, notes: Path, tmp_path: Path
) -> None:
    # Given a file with a space in its name, and a linked folder that leads to it
    page = notes / "my notes.md"
    page.write_text("Elsewhere")
    (tmp_path / "linked").symlink_to(notes)
    async with team_mind.server() as client:
        await client.add_plugin("Journal")

        # When a record is sent in for each path, one of them unescaped
        paths = (
            page.as_uri(),
            f"file://{page}",
            f"file://{tmp_path}/linked/{page.name}",
        )
        for number, uri in enumerate(paths):
            record = entry(uri, f"Entry {number}")
            await client.call("submit_structured", records=[record])

        # Then there is one record, with the last text
        [found] = await client.search("Entry")
    assert (found["uri"], found["metadata"]["text"]) == (page.as_uri(), "Entry 2")


async def test_a_record_is_read_from_the_stored_copy(
    team_mind: TeamMind, notes: Path, website: tuple[Path, str]
) -> None:
    # Given records saved under addresses that lead to nothing or to other text
    _, address = website
    page = notes / "other.md"
    page.write_text("Elsewhere")
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        for uri in (f"{address}/entry/1", page.as_uri()):
            await client.call("submit_structured", records=[entry(uri)])

            # When one is read back
            whole = (await client.call("get_full_document", uri=uri)).data

            # Then Team Mind answers from its own copy
            assert whole["parent"]["metadata"] == {"text": "Today"}


async def test_records_that_share_an_address_all_read_back(team_mind: TeamMind) -> None:
    # Given two plugins that each saved something under one address
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        note = {
            "uri": "note://1",
            "content": "Alpha",
            "media_type": "text/markdown",
        }
        await client.call("ingest_documents", documents=[note])
        await client.call("submit_structured", records=[entry("note://1")])

        # When that address is read back
        whole = await client.call("get_full_document", uri="note://1")

        # Then the reply holds the note, and then the entry
        note, entry_record = whole.text.split("\n", 1)
        assert note == "Alpha"
        assert json.loads(entry_record)["parent"]["metadata"] == {"text": "Today"}
