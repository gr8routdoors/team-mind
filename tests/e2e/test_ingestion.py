"""Ingesting, finding and reading back content through the running server.

Roadmap items: central knowledge gateway, bundle ingestion pipeline, embedded
storage engine, markdown processor, document lifecycle, idempotent ingestion.
"""

import json

import pytest
from known_gaps import known_gap

pytestmark = pytest.mark.asyncio

KEYS = "Rotate the signing keys every quarter."
WHALES = "Blue whales sing at very low frequencies."


async def test_server_starts_and_lists_its_tools(team_mind):
    # Given a fresh installation
    # When a client connects
    async with team_mind.server() as client:
        tools = await client.tools()

    # Then every built-in tool is offered
    assert set(tools) == {
        "semantic_search",
        "retrieve_documents",
        "get_document_segments",
        "get_full_document",
        "ingest_documents",
        "submit_structured",
        "list_record_types",
        "provide_feedback",
        "register_plugin",
        "unregister_plugin",
        "list_plugins",
        "register_tenant",
        "list_tenants",
    }


async def test_local_file_is_ingested_found_and_read_back(team_mind, notes):
    # Given a markdown file with two paragraphs
    page = notes / "handbook.md"
    page.write_text(f"{KEYS}\n\n{WHALES}")

    async with team_mind.server() as client:
        # When it is ingested
        await client.ingest(page)

        # Then each paragraph is found on its own, best match first
        [best, *_] = await client.search(WHALES)
        assert best["metadata"]["chunk"] == WHALES
        assert best["uri"].startswith(page.as_uri())

        # And the whole file reads back
        whole = await client.call("get_full_document", uri=page.as_uri())
        assert whole.text == f"{KEYS}\n\n{WHALES}"


async def test_folder_is_ingested_with_its_subfolders(team_mind, notes):
    # Given files at two levels
    (notes / "keys.md").write_text(KEYS)
    (notes / "sea").mkdir()
    (notes / "sea" / "whales.txt").write_text(WHALES)

    async with team_mind.server() as client:
        # When the folder is ingested
        await client.ingest(notes)

        # Then both files are found
        assert (await client.search(KEYS))[0]["metadata"]["chunk"] == KEYS
        assert (await client.search(WHALES))[0]["metadata"]["chunk"] == WHALES


async def test_stored_content_survives_a_restart(team_mind, notes):
    # Given content saved by one run of the server
    (notes / "keys.md").write_text(KEYS)
    async with team_mind.server() as client:
        await client.ingest(notes / "keys.md")

    # When the server is started again
    async with team_mind.server() as client:
        # Then the content is still there
        assert (await client.search(KEYS))[0]["metadata"]["chunk"] == KEYS


async def test_editing_a_file_replaces_its_old_text(team_mind, notes):
    # Given an ingested file
    page = notes / "keys.md"
    page.write_text(KEYS)
    async with team_mind.server() as client:
        await client.ingest(page)

        # When it is edited and ingested again
        page.write_text(WHALES)
        await client.ingest(page)

        # Then only the new text is left
        found = await client.search(KEYS)
        assert [record["metadata"]["chunk"] for record in found] == [WHALES]


async def test_ingesting_an_unchanged_file_again_changes_nothing(team_mind, notes):
    # Given an ingested file that someone has rated
    page = notes / "keys.md"
    page.write_text(KEYS)
    async with team_mind.server() as client:
        await client.ingest(page)
        [before] = await client.search(KEYS)
        await client.rate(before, 4)

        # When it is ingested again without an edit
        await client.ingest(page)

        # Then it is the same record, with its rating
        [after] = await client.search(KEYS)
        assert (after["id"], after["usage_score"]) == (before["id"], 4)


async def test_text_sent_in_is_found(team_mind):
    # Given text that exists nowhere else
    note = {"uri": "note://1", "content": KEYS, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        # When it is sent in
        await client.call("ingest_documents", documents=[note])

        # Then it is found
        assert (await client.search(KEYS))[0]["metadata"]["chunk"] == KEYS


async def test_text_nobody_can_store_is_reported(team_mind):
    # Given text in a format that no plugin reads
    table = {"uri": "note://table", "content": "a,b", "media_type": "text/csv"}
    async with team_mind.server() as client:
        # When it is sent in
        reply = await client.call("ingest_documents", documents=[table])

        # Then the caller hears that it was not stored
        assert "Not stored" in reply.text
        assert "note://table" in reply.text


@known_gap("a file that no plugin reads is reported as queued")
async def test_unsupported_file_is_reported(team_mind, notes):
    # Given a file in a format that no plugin reads
    script = notes / "script.py"
    script.write_text("print('hello')")
    async with team_mind.server() as client:
        # When it is ingested
        reply = await client.ingest(script)

        # Then the caller hears that it was not stored
        assert "Successfully queued" not in reply.text
        assert "script.py" in reply.text


@known_gap("one item that cannot be read stops the whole batch")
async def test_good_files_are_kept_when_one_is_missing(team_mind, notes):
    # Given one real file and one that does not exist
    (notes / "keys.md").write_text(KEYS)
    async with team_mind.server() as client:
        # When both are ingested together
        reply = await client.ingest(notes / "missing.md", notes / "keys.md")

        # Then the real one is stored and the missing one is named
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        assert "missing.md" in reply.text


@known_gap("a path with a space or an accent is not found")
@pytest.mark.parametrize("name", ["my notes.md", "café.md"])
async def test_ordinary_file_names_work(team_mind, notes, name):
    # Given a file whose name has a space or an accent
    page = notes / name
    page.write_text(KEYS)
    async with team_mind.server() as client:
        # When it is ingested
        await client.ingest(page)

        # Then it is found and reads back
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        whole = await client.call("get_full_document", uri=page.as_uri())
        assert whole.text == KEYS


@known_gap("one text item with no type rejects the good items sent with it")
async def test_good_text_is_kept_when_one_item_has_no_type(team_mind):
    # Given one complete text item and one with no media type
    good = {"uri": "note://good", "content": KEYS, "media_type": "text/markdown"}
    untyped = {"uri": "note://untyped", "content": WHALES}
    async with team_mind.server() as client:
        # When both are sent in together
        reply = await client.call("ingest_documents", documents=[good, untyped])

        # Then the good one is stored and the other is named
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        assert "note://untyped" in reply.text


@known_gap("web pages are reported as queued and never stored")
async def test_web_page_is_ingested_found_and_read_back(team_mind, website):
    # Given a page on a web server
    folder, address = website
    (folder / "keys.md").write_text(KEYS)
    async with team_mind.server() as client:
        # When its address is ingested
        await client.call("ingest_documents", uris=[f"{address}/keys.md"])

        # Then it is found and reads back whole
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        whole = await client.call("get_full_document", uri=f"{address}/keys.md")
        assert whole.text == KEYS


@known_gap("text sent in comes back as its paragraphs, not as it was sent")
async def test_text_sent_in_reads_back_as_it_was_sent(team_mind):
    # Given text with its own spacing
    text = f"# Rules\n\n\n{KEYS}\n\n   {WHALES}\n"
    note = {"uri": "note://1", "content": text, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        # When it is sent in and read back
        await client.call("ingest_documents", documents=[note])
        whole = await client.call("get_full_document", uri="note://1")

        # Then the original text is in the reply, unchanged
        assert text in whole.text or json.dumps(text) in whole.text


@known_gap("text saved under a web address is fetched from the web instead")
async def test_text_saved_under_a_web_address_reads_back(team_mind, website):
    # Given text saved under an address where nothing is served
    _, address = website
    note = {
        "uri": f"{address}/not-there.md",
        "content": KEYS,
        "media_type": "text/markdown",
    }
    async with team_mind.server() as client:
        await client.call("ingest_documents", documents=[note])

        # When it is read back
        whole = await client.call("get_full_document", uri=note["uri"])

        # Then Team Mind answers from its own copy
        assert not whole.is_error
        assert KEYS in whole.text


@known_gap("search matches exact text only, because embeddings are a placeholder")
async def test_reworded_questions_find_the_right_document(team_mind, notes):
    # Given notes on eight different subjects, and a reworded question for some
    subjects = {
        "keys": "Rotate the signing keys every quarter.",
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

    async with team_mind.server() as client:
        await client.ingest(notes)

        # When each question is asked
        # Then the right note is among the first three
        for question, subject in questions.items():
            top = await client.search(question, limit=3)
            assert subjects[subject] in [r["metadata"]["chunk"] for r in top], question
