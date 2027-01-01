"""Keeping separate tenants' data apart, and finding it again.

Roadmap item: multi-tenancy and metadata search.
"""

from pathlib import Path

from installation import TeamMind


async def test_each_tenant_has_its_own_data_file(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a note
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        # When it is ingested for one tenant
        await client.ingest(notes, tenant_id="acme")

        # Then that tenant exists with its own file, and no other tenant sees it
        tenants = (await client.call("list_tenants")).data
        assert {tenant["tenant_id"] for tenant in tenants} == {"default", "acme"}
        assert (team_mind.data_dir / "tenants" / "acme" / "data.sqlite").is_file()
        assert await client.by_score(tenant_ids=["default"]) == []
        reply = await client.call("get_full_document", uri=(notes / "a.md").as_uri())
        assert "Nothing has been ingested" in reply.text


async def test_records_can_be_filtered_by_their_metadata(team_mind: TeamMind) -> None:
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


async def test_a_tenant_name_that_is_not_a_folder_name_is_refused(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a note and tenant names that would lead to another folder
    (notes / "a.md").write_text("Alpha")
    names = ["../../elsewhere", "..", ".", "a/b", "a\\b", "Default", str(notes / "new")]
    before = sorted(team_mind.data_dir.parent.rglob("*"))
    async with team_mind.server() as client:
        for name in names:
            # When the name is used to add a tenant or to store something
            added = await client.call("register_tenant", tenant_id=name)
            ingested = await client.ingest(notes, tenant_id=name)

            # Then it is refused, and the caller hears why
            assert "Invalid tenant id" in added.text
            assert "Invalid tenant id" in ingested.text
        tenants = (await client.call("list_tenants")).data
    from_shell = [
        team_mind.run("ingest", str(notes), "--tenant-id", name) for name in names
    ]

    # And no tenant or folder was made for it
    assert [tenant["tenant_id"] for tenant in tenants] == ["default"]
    for run in from_shell:
        assert run.returncode == 2
        assert "Invalid tenant id" in run.stderr
        assert "Traceback" not in run.stderr
    made = set(team_mind.data_dir.parent.rglob("*")) - set(before)
    assert all(path.is_relative_to(team_mind.data_dir) for path in made)
    assert list(team_mind.data_dir.glob("tenants/*")) == []


async def test_a_tenants_content_can_be_found_read_and_rated(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a note that belongs to one tenant
    page = notes / "a.md"
    page.write_text("Alpha")
    async with team_mind.server() as client:
        await client.ingest(notes, tenant_id="acme")

        # When that tenant is searched
        found = await client.search("Alpha", tenant_ids=["acme"])

        # Then the note is found, names its tenant, and can be rated and read there
        assert [(r["tenant_id"], r["metadata"]["chunk"]) for r in found] == [
            ("acme", "Alpha")
        ]
        rated = await client.rate(found[0], 5)
        assert rated["usage_score"] == 5
        [best, *_] = await client.by_score(tenant_ids=["acme"])
        assert (best["tenant_id"], best["usage_score"]) == ("acme", 5)
        whole, segments = [
            await client.call(tool, uri=page.as_uri(), tenant_id="acme")
            for tool in ("get_full_document", "get_document_segments")
        ]
        assert whole.text == "Alpha"
        assert [s["metadata"]["chunk"] for s in segments.data["segments"]] == ["Alpha"]


async def test_a_search_without_a_tenant_covers_all_of_them(
    team_mind: TeamMind, notes: Path
) -> None:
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


async def test_an_unknown_option_is_refused(team_mind: TeamMind) -> None:
    # Given a running server
    async with team_mind.server() as client:
        # When a search is given an option that does not exist
        reply = await client.call("semantic_search", query="Alpha", tenat="acme")

        # Then the caller hears about it
        assert reply.is_error
        assert "tenat" in reply.text


async def test_a_search_can_be_kept_to_records_with_certain_metadata(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given two stored notes
    (notes / "a.md").write_text("Alpha")
    (notes / "b.md").write_text("Beta")
    async with team_mind.server() as client:
        await client.ingest(notes)
        only_beta = {"metadata_filters": {"chunk": "Beta"}}

        # When a search asks for certain metadata, with or without a query
        by_meaning = await client.search("Alpha", **only_beta)
        by_score = await client.call("semantic_search", **only_beta)

        # Then only the note that has it is found
        assert [r["metadata"]["chunk"] for r in by_meaning] == ["Beta"]
        assert [r["metadata"]["chunk"] for r in by_score.data] == ["Beta"]

        # And a number or a boolean can be asked for, which no text equals
        for value in (1, 1.5, True):
            assert await client.search("Alpha", metadata_filters={"chunk": value}) == []

        # And a value that no metadata field can equal is refused
        wrong = await client.call(
            "semantic_search", metadata_filters={"chunk": ["Beta"]}
        )
        assert wrong.is_error
        assert "is not of type 'string', 'number', 'boolean'" in wrong.text
