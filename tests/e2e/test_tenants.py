"""Keeping separate tenants' data apart, and finding it again.

Roadmap item: multi-tenancy and metadata search.
"""

import pytest
from known_gaps import known_gap

pytestmark = pytest.mark.asyncio


async def test_each_tenant_has_its_own_data_file(team_mind, notes):
    # Given a note
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        # When it is ingested for one tenant
        await client.ingest(notes, tenant_id="acme")

        # Then that tenant exists with its own file, and no other tenant sees it
        tenants = (await client.call("list_tenants")).data
        assert {tenant["tenant_id"] for tenant in tenants} == {"default", "acme"}
        assert (team_mind.data_dir / "tenants" / "acme" / "data.sqlite").is_file()
        assert await client.by_score() == []


async def test_records_can_be_filtered_by_their_metadata(team_mind):
    # Given a happy entry and a sad one
    moods = {"journal://1": "happy", "journal://2": "sad"}
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        await client.call(
            "submit_structured",
            records=[
                {
                    "record_type": "journal_entry",
                    "uri": uri,
                    "payload": {"text": "Today", "mood": mood},
                }
                for uri, mood in moods.items()
            ],
        )

        # When records are filtered by mood
        found = await client.by_score(metadata_filters={"mood": "sad"})

        # Then only the match comes back
        assert [record["uri"] for record in found] == ["journal://2"]


@known_gap("no search reaches any tenant but the default one")
async def test_a_tenants_content_can_be_found_read_and_rated(team_mind, notes):
    # Given a note that belongs to one tenant
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.ingest(notes, tenant_id="acme")

        # When that tenant is searched
        found = await client.search("Alpha", tenant_ids=["acme"])

        # Then the note is found, names its tenant, and can be rated there
        assert [(r["tenant_id"], r["metadata"]["chunk"]) for r in found] == [
            ("acme", "Alpha")
        ]
        rated = await client.rate(found[0], 5, tenant_id="acme")
        assert rated["usage_score"] == 5


@known_gap("a search without a tenant covers the default one only")
async def test_a_search_without_a_tenant_covers_all_of_them(team_mind, notes):
    # Given two tenants with a note each
    (notes / "a.md").write_text("Alpha")
    (notes / "b.md").write_text("Beta")
    async with team_mind.server() as client:
        await client.ingest(notes / "a.md", tenant_id="acme")
        await client.ingest(notes / "b.md", tenant_id="globex")

        # When a search names no tenant
        found = await client.search("Alpha")

        # Then both notes are found, each with its tenant
        assert [(r.get("tenant_id"), r["metadata"]["chunk"]) for r in found] == [
            ("acme", "Alpha"),
            ("globex", "Beta"),
        ]


@known_gap("an option a tool does not know is ignored")
async def test_an_unknown_option_is_refused(team_mind):
    # Given a running server
    async with team_mind.server() as client:
        # When a search is given an option that does not exist
        reply = await client.call("semantic_search", query="Alpha", tenat="acme")

        # Then the caller hears about it
        assert reply.is_error
        assert "tenat" in reply.text
