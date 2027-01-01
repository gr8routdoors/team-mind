"""Adding plugins to the running server, and what they can do there.

Roadmap items: plugin data contracts, plugin developer guide, plugin lifecycle
management, semantic type routing, record type rename, document segments.
"""

import json
from pathlib import Path

import pytest
from installation import Client, JsonObject, TeamMind

MARKDOWN_PLUGIN = "team_mind_mcp.markdown.MarkdownPlugin"


@pytest.fixture
def log(tmp_path: Path) -> Path:
    """The file that the EventLog plugin writes to."""
    path = tmp_path / "events.jsonl"
    path.touch()
    return path


async def _plugin_names(client: Client) -> set[str]:
    """The names of the plugins that the server has."""
    return {plugin["name"] for plugin in (await client.call("list_plugins")).data}


def logged(log: Path) -> list[str]:
    """The record type of each event an EventLog plugin was told about."""
    return [json.loads(line)["record_type"] for line in log.read_text().splitlines()]


async def test_the_list_of_plugins_says_which_are_enabled(team_mind: TeamMind) -> None:
    # Given a server with a plugin that was given no semantic types
    async with team_mind.server() as client:
        await client.add_plugin("FileNames")

        # When the plugins are listed
        plugins = (await client.call("list_plugins")).data

        # Then only that one isn't enabled
        assert [p["name"] for p in plugins if not p["enabled"]] == ["file_names"]


async def test_every_record_type_can_be_discovered(team_mind: TeamMind) -> None:
    # Given a server with an added plugin
    async with team_mind.server() as client:
        await client.add_plugin("Journal")

        # When the record types are listed
        listed = (await client.call("list_record_types")).data

        # Then built-in and added ones are there, each with its schema
        by_name = {record_type["name"]: record_type for record_type in listed}
        assert set(by_name) == {"markdown_source", "markdown_chunk", "journal_entry"}
        assert all(record_type["schema"] for record_type in listed)


async def test_a_search_can_be_limited_to_a_plugin_or_record_type(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given records from two plugins
    (notes / "a.md").write_text("Alpha")
    record = {
        "record_type": "journal_entry",
        "uri": "journal://1",
        "payload": {"text": "Alpha"},
    }
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        await client.ingest(notes)
        await client.call("submit_structured", records=[record])
        assert len(await client.search("Alpha")) == 2

        # When the search is limited
        by_plugin = await client.search("Alpha", plugins=["journal"])
        by_type = await client.search("Alpha", record_types=["markdown_chunk"])

        # Then only the matching kind comes back
        assert [r["record_type"] for r in by_plugin] == ["journal_entry"]
        assert [r["plugin"] for r in by_type] == ["markdown_plugin"]


async def test_an_added_plugin_survives_a_restart_until_removed(
    team_mind: TeamMind,
) -> None:
    # Given a plugin added in one run of the server
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        assert "count_journal_entries" in await client.tools()

    # When the server starts again, then its tool is there
    async with team_mind.server() as client:
        assert "count_journal_entries" in await client.tools()

        # And when it is removed, then its tool is gone
        await client.call("unregister_plugin", plugin_name="journal")
        assert "count_journal_entries" not in await client.tools()

    # And it stays gone
    async with team_mind.server() as client:
        assert "count_journal_entries" not in await client.tools()


async def test_the_removed_markdown_plugin_stays_removed(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a server whose built-in Markdown plugin was removed
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.call("unregister_plugin", plugin_name="markdown_plugin")

    # When the server starts again, then the plugin is still away
    async with team_mind.server() as client:
        assert "markdown_plugin" not in await _plugin_names(client)

        # And when it is added again, then it works as before
        await client.call(
            "register_plugin", module_path=MARKDOWN_PLUGIN, semantic_types=["*"]
        )
        await client.ingest(notes)
        assert len(await client.search("Alpha")) == 1


async def test_the_markdown_plugin_keeps_its_changed_settings(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given the built-in Markdown plugin, added again for recipes only
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.call("unregister_plugin", plugin_name="markdown_plugin")
        await client.call(
            "register_plugin", module_path=MARKDOWN_PLUGIN, semantic_types=["recipes"]
        )

    # When the server starts again, and files are ingested there and from the shell
    async with team_mind.server() as client:
        await client.ingest(notes)
        team_mind.run("ingest", str(notes))

        # Then it still receives nothing but recipes
        assert await client.search("Alpha") == []
        team_mind.run("ingest", str(notes), "--semantic-type", "recipes")
        assert len(await client.search("Alpha")) == 1


async def test_a_removed_core_tool_is_back_after_a_restart(team_mind: TeamMind) -> None:
    # Given a server without the tools that manage plugins
    async with team_mind.server() as client:
        await client.call("unregister_plugin", plugin_name="lifecycle_plugin")
        assert "register_plugin" not in await client.tools()

    # When the server starts again, then they are there
    async with team_mind.server() as client:
        assert "register_plugin" in await client.tools()


async def test_an_added_tool_can_read_stored_records(team_mind: TeamMind) -> None:
    # Given a plugin that stores records and has a tool to count them
    record = {
        "record_type": "journal_entry",
        "uri": "journal://1",
        "payload": {"text": "Today"},
    }
    async with team_mind.server() as client:
        await client.add_plugin("Journal")
        await client.call("submit_structured", records=[record])

        # When its tool is called
        reply = await client.call("count_journal_entries")

        # Then it sees what is stored
        assert reply.text == "1"


async def test_content_goes_only_to_plugins_for_its_semantic_type(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a plugin that handles contracts only
    (notes / "a.md").write_text("Alpha")
    (notes / "b.md").write_text("Beta")
    async with team_mind.server() as client:
        await client.add_plugin("FileNames", semantic_types=["contracts"])

        # When one file is ingested as a contract and one is not
        await client.ingest(notes / "a.md", semantic_types=["contracts"])
        await client.ingest(notes / "b.md", semantic_types=["recipes"])

        # Then the plugin saw the contract only, and markdown handled both
        names = await client.search("Alpha", plugins=["file_names"])
        assert [r["metadata"]["name"] for r in names] == ["a.md"]
        chunks = await client.search("Alpha", plugins=["markdown_plugin"])
        assert [r["metadata"]["chunk"] for r in chunks] == ["Alpha", "Beta"]


async def test_a_plugin_can_be_given_other_semantic_types(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a plugin that handles contracts only
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.add_plugin("FileNames", semantic_types=["contracts"])

        # When it is added again for recipes, and the server starts again
        await client.add_plugin("FileNames", semantic_types=["recipes"])
    async with team_mind.server() as client:
        await client.ingest(notes, semantic_types=["contracts"])
        assert await client.search("Alpha", plugins=["file_names"]) == []

        # Then it receives recipes instead of contracts
        await client.ingest(notes, semantic_types=["recipes"])
        names = await client.search("Alpha", plugins=["file_names"])
        assert [r["metadata"]["name"] for r in names] == ["a.md"]


async def test_an_observer_hears_what_was_stored(
    team_mind: TeamMind, notes: Path, log: Path
) -> None:
    # Given an observer
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.add_plugin("EventLog", config={"path": str(log)})

        # When a file is ingested
        await client.ingest(notes)

        # Then the observer is told about the document and its paragraph
        assert logged(log) == ["markdown_source", "markdown_chunk"]


async def test_a_plugin_cannot_be_added_for_no_file_types_at_all(
    team_mind: TeamMind,
) -> None:
    # Given a running server
    async with team_mind.server() as client:
        # When a processor is added with an empty list of file types
        reply = await client.call(
            "register_plugin",
            module_path="sample_plugins.FileNames",
            supported_media_types=[],
        )

        # Then the caller is told, rather than getting a plugin that never runs
        assert reply.is_error
        assert "file_names" not in await _plugin_names(client)


async def test_a_misspelled_event_filter_is_refused(
    team_mind: TeamMind, log: Path
) -> None:
    # Given a running server
    async with team_mind.server() as client:
        # When an observer is added with a filter the server doesn't know
        reply = await client.call(
            "register_plugin",
            module_path="sample_plugins.EventLog",
            config={"path": str(log)},
            event_filter={"record_type": ["journal_entry"]},
        )

        # Then the caller is told, rather than getting every event
        assert reply.is_error
        assert "'record_type' was unexpected" in reply.text


async def test_an_observer_hears_only_what_it_asked_for(
    team_mind: TeamMind, notes: Path, log: Path
) -> None:
    # Given an observer added for journal entries only
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.add_plugin(
            "EventLog",
            config={"path": str(log)},
            event_filter={"record_types": ["journal_entry"]},
        )

        # When a markdown file and a journal entry are stored
        await client.ingest(notes)
        await client.add_plugin("Journal")
        entry = {
            "uri": "journal://1",
            "record_type": "journal_entry",
            "payload": {"text": "Alpha"},
        }
        await client.call("submit_structured", records=[entry])

        # Then the observer is told about the entry only
        assert logged(log) == ["journal_entry"]

    # And the same holds after a restart
    async with team_mind.server() as client:
        (notes / "b.md").write_text("Beta")
        await client.ingest(notes)
        assert logged(log) == ["journal_entry"]


async def test_a_plugin_gets_only_the_file_types_it_was_added_for(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a plugin added for Python files only
    (notes / "a.md").write_text("Alpha")
    (notes / "b.py").write_text("print('hello')")
    async with team_mind.server() as client:
        await client.add_plugin(
            "FileNames", semantic_types=["*"], supported_media_types=["text/x-python"]
        )

        # When a markdown and a Python file are ingested
        await client.ingest(notes)

        # Then it saw the Python file only
        names = await client.search("b.py", plugins=["file_names"])
        assert [record["metadata"]["name"] for record in names] == ["b.py"]

    # And the same holds after a restart
    (notes / "c.md").write_text("Gamma")
    (notes / "d.py").write_text("print('bye')")
    async with team_mind.server() as client:
        await client.ingest(notes)
        names = await client.search("b.py", plugins=["file_names"])
        assert {record["metadata"]["name"] for record in names} == {"b.py", "d.py"}


@pytest.mark.parametrize(
    ("plugin", "option"),
    [
        ("FileNames", {"event_filter": {"plugins": ["markdown_plugin"]}}),
        ("EventLog", {"supported_media_types": ["text/x-python"]}),
        ("EventLog", {"semantic_types": ["recipes"]}),
    ],
)
async def test_an_option_that_a_plugin_has_no_use_for_is_refused(
    team_mind: TeamMind, log: Path, plugin: str, option: JsonObject
) -> None:
    # Given a running server
    config = {"config": {"path": str(log)}} if plugin == "EventLog" else {}
    async with team_mind.server() as client:
        # When a plugin is added with an option that couldn't change anything
        reply = await client.call(
            "register_plugin",
            module_path=f"sample_plugins.{plugin}",
            **config,
            **option,
        )

        # Then the caller is told, and the plugin isn't added
        assert reply.is_error
        [name] = option
        assert f"takes no {name}" in reply.text
        assert not {"file_names", "event_log"} & await _plugin_names(client)


@pytest.mark.parametrize(
    ("plugin", "config"),
    [
        ("FileNames", {"colour": "blue"}),
        ("EventLog", {"path": "events.jsonl", "colour": "blue"}),
    ],
)
async def test_a_config_that_a_plugin_does_not_take_is_refused(
    team_mind: TeamMind, plugin: str, config: dict[str, str]
) -> None:
    # Given a running server
    async with team_mind.server() as client:
        # When a plugin is added with a setting that it doesn't have
        reply = await client.call(
            "register_plugin", module_path=f"sample_plugins.{plugin}", config=config
        )

        # Then the caller is told, and the plugin isn't added
        assert reply.is_error
        assert "colour" in reply.text
        assert not {"file_names", "event_log"} & await _plugin_names(client)


async def test_one_failing_plugin_does_not_hide_what_others_stored(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a plugin that breaks on everything
    (notes / "a.md").write_text("Alpha")
    async with team_mind.server() as client:
        await client.add_plugin("AlwaysFails", semantic_types=["*"])

        # When a file is ingested that the markdown plugin stores
        reply = await client.ingest(notes)
        assert len(await client.search("Alpha")) == 1

        # Then the reply says what was stored, and which plugin failed
        assert "Stored 1 item." in reply.text
        assert "always_fails" in reply.text
        assert "this plugin is broken" in reply.text


async def test_a_refused_plugin_leaves_nothing_behind(team_mind: TeamMind) -> None:
    # Given a plugin that offers a tool whose name is taken
    async with team_mind.server() as client:
        # When it is added
        reply = await client.call(
            "register_plugin", module_path="sample_plugins.SearchImpostor"
        )

        # Then it is refused for that, and none of its tools are offered
        assert reply.is_error
        assert "semantic_search" in reply.text
        assert "impostor_action" not in await client.tools()
        assert "search_impostor" not in await _plugin_names(client)

        # And search works as before
        assert await client.search("Alpha") == []


async def test_paragraphs_are_stored_as_segments_of_their_document(
    team_mind: TeamMind,
) -> None:
    # Given text with two paragraphs, sent in as one document
    note = {
        "uri": "note://1",
        "content": "Alpha\n\nBeta",
        "media_type": "text/markdown",
    }
    async with team_mind.server() as client:
        await client.call("ingest_documents", documents=[note])
        [first, second] = await client.search("Alpha")
        assert first["parent_id"] == second["parent_id"]

        # When one paragraph is rated and the document is read
        await client.rate(first, 4)
        document = (await client.call("get_document_segments", uri="note://1")).data

        # Then it holds both in order, with their combined score
        assert [s["metadata"]["chunk"] for s in document["segments"]] == [
            "Alpha",
            "Beta",
        ]
        assert document["parent"]["aggregate_score"] == 2


async def test_a_files_segments_can_be_read(team_mind: TeamMind, notes: Path) -> None:
    # Given an ingested file with two paragraphs
    page = notes / "a.md"
    page.write_text("Alpha\n\nBeta")
    async with team_mind.server() as client:
        await client.ingest(page)

        # When its segments are asked for
        reply = await client.call("get_document_segments", uri=page.as_uri())

        # Then both come back with a combined score
        chunks = [s["metadata"]["chunk"] for s in reply.data["segments"]]
        assert chunks == ["Alpha", "Beta"]
        assert reply.data["parent"]["aggregate_score"] == 0

        # And asking by one segment's address finds the same document
        [segment, _] = reply.data["segments"]
        by_segment = await client.call("get_document_segments", uri=segment["uri"])
        assert by_segment.data == reply.data


async def test_asking_for_segments_of_an_unknown_document_says_so(
    team_mind: TeamMind,
) -> None:
    # Given a server with nothing stored
    async with team_mind.server() as client:
        # When an unknown address is asked for
        reply = await client.call("get_document_segments", uri="note://none")

        # Then the reply says that nothing was ingested there
        assert reply.is_error
        assert "Nothing has been ingested under note://none" in reply.text
