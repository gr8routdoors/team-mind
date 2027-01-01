"""Ingesting, finding and reading back content through the running server.

Roadmap items: central knowledge gateway, bundle ingestion pipeline, embedded
storage engine, markdown processor, document lifecycle, idempotent ingestion.
"""

from pathlib import Path

import pytest
from installation import TeamMind

KEYS = "Rotate the signing keys every quarter."
WHALES = "Blue whales sing at very low frequencies."


async def test_server_starts_and_lists_its_tools(team_mind: TeamMind) -> None:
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
        "list_feedback",
        "register_plugin",
        "unregister_plugin",
        "list_plugins",
        "register_tenant",
        "list_tenants",
    }


async def test_local_file_is_ingested_found_and_read_back(
    team_mind: TeamMind, notes: Path
) -> None:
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


async def test_folder_is_ingested_with_its_subfolders(
    team_mind: TeamMind, notes: Path
) -> None:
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


async def test_stored_content_survives_a_restart(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given content saved by one run of the server
    (notes / "keys.md").write_text(KEYS)
    async with team_mind.server() as client:
        await client.ingest(notes / "keys.md")

    # When the server is started again
    async with team_mind.server() as client:
        # Then the content is still there
        assert (await client.search(KEYS))[0]["metadata"]["chunk"] == KEYS


async def test_editing_a_file_replaces_its_old_text(
    team_mind: TeamMind, notes: Path
) -> None:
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


async def test_ingesting_an_unchanged_file_again_changes_nothing(
    team_mind: TeamMind, notes: Path
) -> None:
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


async def test_text_sent_in_is_found(team_mind: TeamMind) -> None:
    # Given text that exists nowhere else
    note = {"uri": "note://1", "content": KEYS, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        # When it is sent in
        await client.call("ingest_documents", documents=[note])

        # Then it is found
        assert (await client.search(KEYS))[0]["metadata"]["chunk"] == KEYS


async def test_text_nobody_can_store_is_reported(team_mind: TeamMind) -> None:
    # Given text in a format that no plugin reads
    table = {"uri": "note://table", "content": "a,b", "media_type": "text/csv"}
    async with team_mind.server() as client:
        # When it is sent in
        reply = await client.call("ingest_documents", documents=[table])

        # Then the caller hears that it was not stored
        assert "Not stored" in reply.text
        assert "note://table" in reply.text


async def test_unsupported_file_is_reported(team_mind: TeamMind, notes: Path) -> None:
    # Given a file in a format that no plugin reads
    script = notes / "script.py"
    script.write_text("print('hello')")
    async with team_mind.server() as client:
        # When it is ingested
        reply = await client.ingest(script)

        # Then the caller hears that it was not stored
        assert "Nothing was stored." in reply.text
        assert "script.py" in reply.text


async def test_good_files_are_kept_when_one_is_missing(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given one real file and one that does not exist
    (notes / "keys.md").write_text(KEYS)
    async with team_mind.server() as client:
        # When both are ingested together
        reply = await client.ingest(notes / "missing.md", notes / "keys.md")

        # Then the real one is stored and the missing one is named
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        assert "missing.md" in reply.text


@pytest.mark.parametrize("name", ["my notes.md", "café.md"])
async def test_ordinary_file_names_work(
    team_mind: TeamMind, notes: Path, name: str
) -> None:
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


@pytest.mark.parametrize("name", ["my notes.md", "café.md"])
async def test_two_spellings_of_one_path_are_one_document(
    team_mind: TeamMind, notes: Path, name: str
) -> None:
    # Given a file whose path can be written escaped or as it is
    page = notes / name
    page.write_text(KEYS)
    as_written = f"file://{page}"
    async with team_mind.server() as client:
        # When both spellings are ingested
        await client.call("ingest_documents", uris=[as_written, page.as_uri()])
        await client.call("ingest_documents", uris=[as_written])

        # Then there is one copy, and both spellings read it back
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        for spelling in (as_written, page.as_uri()):
            whole = await client.call("get_full_document", uri=spelling)
            assert whole.text == KEYS


async def test_a_part_of_a_document_is_ingested_as_the_document(
    team_mind: TeamMind, notes: Path, website: tuple[Path, str]
) -> None:
    # Given a file and a web page that are stored
    file = notes / "tea.md"
    file.write_text("Green tea.\n\nBlack tea.")
    folder, address = website
    (folder / "tea.md").write_text("Mint tea.")
    page = f"{address}/tea.md"
    async with team_mind.server() as client:
        await client.call("ingest_documents", uris=[file.as_uri(), page])
        before = [found["uri"] for found in await client.search("tea", limit=9)]

        # When the address of a part of each is ingested, after a change to the file
        file.write_text("White tea.\n\nBlack tea.")
        await client.call(
            "ingest_documents",
            uris=[f"{file.as_uri()}#chunk-0"],
            documents=[{"uri": f"{page}#part", "media_type": "text/markdown"}],
        )
        found = await client.search("tea", limit=9)

        # Then there is still one document for each, and the change is in it
        assert sorted(result["uri"] for result in found) == sorted(before)
        assert "White tea." in [result["metadata"]["chunk"] for result in found]

        # And the address that was given leads to the document
        [stored] = [result for result in found if page in result["uri"]]
        await client.rate(stored, 3)
        whole = await client.call("get_full_document", uri=f"{page}#part")
        assert whole.text == "Mint tea."
        [entry] = await client.feedback_on(f"{page}#part")
        assert entry["signal"] == 3


async def test_a_text_sent_for_a_part_is_found_before_the_whole(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a stored file, and a text that was sent in for a part of it
    file = notes / "tea.md"
    file.write_text("Green tea.")
    part = f"{file.as_uri()}#summary"
    note = {"uri": part, "content": "All tea.", "media_type": "text/markdown"}
    async with team_mind.server() as client:
        await client.call("ingest_documents", uris=[file.as_uri()], documents=[note])

        # When the address of a paragraph that the text no longer has is read
        whole = await client.call("get_full_document", uri=f"{part}#chunk-7")

        # Then the text for the part comes back, and not the file
        assert whole.text == "All tea."


async def test_a_file_replaces_text_sent_under_another_spelling(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a text sent in under the unescaped address of a file
    page = notes / "my notes.md"
    page.write_text(WHALES)
    as_written = f"file://{page}"
    note = {"uri": as_written, "content": KEYS, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        await client.call("ingest_documents", documents=[note])
        whole = await client.call("get_full_document", uri=as_written)
        assert whole.text == KEYS

        # When the file is ingested
        await client.call("ingest_documents", uris=[as_written])

        # Then both spellings give the file, and the text is gone
        for spelling in (as_written, page.as_uri()):
            whole = await client.call("get_full_document", uri=spelling)
            assert whole.text == WHALES
        assert KEYS not in [r["metadata"]["chunk"] for r in await client.search(KEYS)]


async def test_two_spellings_with_different_texts_are_refused(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given two texts for one path, which is spelled in two ways
    page = notes / "my notes.md"
    documents = [
        {"uri": uri, "content": text, "media_type": "text/markdown"}
        for uri, text in ((page.as_uri(), KEYS), (f"file://{page}", WHALES))
    ]

    # When both are sent in one call
    async with team_mind.server() as client:
        reply = await client.call("ingest_documents", documents=documents)

        # Then neither is stored
        assert "different sources" in reply.text
        assert await client.search(KEYS) == []


@pytest.mark.parametrize("name", ["c#.md", "why?.md", "100%20.md", "a;b.md"])
async def test_names_with_reserved_characters_work_escaped(
    team_mind: TeamMind, notes: Path, name: str
) -> None:
    # Given a file whose name holds a character that means something in a URI
    page = notes / name
    page.write_text(KEYS)
    async with team_mind.server() as client:
        # When it is ingested with its folder, and by its escaped address
        await client.ingest(notes)
        await client.ingest(page)

        # Then there is one copy, and it reads back
        assert len(await client.search(KEYS)) == 1
        whole = await client.call("get_full_document", uri=page.as_uri())
        assert whole.text == KEYS


@pytest.mark.parametrize(
    ("bad", "named"),
    [
        ({"content": WHALES, "media_type": "text/plain"}, "'uri' is a required"),
        ("just text", "item 2 of documents"),
        ({"uri": "note://untyped", "content": WHALES}, "note://untyped"),
        ({"uri": "", "content": WHALES, "media_type": "text/plain"}, "empty uri"),
    ],
)
async def test_good_text_is_kept_when_one_item_is_incomplete(
    team_mind: TeamMind, bad: dict[str, str] | str, named: str
) -> None:
    # Given one complete text item and one without its type or address
    good = {"uri": "note://good", "content": KEYS, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        # When both are sent in together
        reply = await client.call("ingest_documents", documents=[good, bad])

        # Then the good one is stored and the other is named
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        assert named in reply.text


async def test_web_page_is_ingested_found_and_read_back(
    team_mind: TeamMind, website: tuple[Path, str]
) -> None:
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


async def test_text_sent_in_reads_back_as_it_was_sent(team_mind: TeamMind) -> None:
    # Given text with its own spacing
    text = f"# Rules\n\n\n{KEYS}\n\n   {WHALES}\n"
    note = {"uri": "note://1", "content": text, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        # When it is sent in and read back
        await client.call("ingest_documents", documents=[note])
        whole = await client.call("get_full_document", uri="note://1")

        # Then the original text comes back, unchanged
        assert whole.text == text


async def test_text_sent_in_is_read_from_the_stored_copy(
    team_mind: TeamMind, notes: Path, website: tuple[Path, str]
) -> None:
    # Given text sent in under addresses that lead to nothing or to other text
    _, address = website
    (notes / "other.md").write_text(WHALES)
    async with team_mind.server() as client:
        for uri in (f"{address}/not-there.md", (notes / "other.md").as_uri()):
            note = {"uri": uri, "content": KEYS, "media_type": "text/markdown"}
            await client.call("ingest_documents", documents=[note])

            # When the text or one of its passages is read back
            whole = await client.call("get_full_document", uri=uri)
            passage = await client.call("get_full_document", uri=f"{uri}#chunk-0")

            # Then Team Mind answers from its own copy
            assert (whole.text, passage.text) == (KEYS, KEYS)


async def test_text_sent_to_any_plugin_is_kept(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a plugin that stores a document's name but not its text
    page = notes / "other.md"
    page.write_text(WHALES)
    note = {"uri": page.as_uri(), "content": KEYS, "media_type": "text/plain"}
    async with team_mind.server() as client:
        await client.add_plugin("FileNames", semantic_types=["names"])

        # When text is sent in under the address of a file, first and again
        for _ in range(2):
            await client.call(
                "ingest_documents", documents=[note], semantic_types=["names"]
            )
            whole = await client.call("get_full_document", uri=note["uri"])

            # Then the text that was sent comes back, not the file
            assert whole.text == KEYS


async def test_a_malformed_reference_does_not_stop_the_others(
    team_mind: TeamMind, notes: Path
) -> None:
    # Given a file, and a reference that isn't text
    page = notes / "a.md"
    page.write_text(KEYS)
    async with team_mind.server() as client:
        # When both are sent in together
        reply = await client.call("ingest_documents", uris=[7, page.as_uri()])

        # Then the file is stored and the other is named
        assert [r["metadata"]["chunk"] for r in await client.search(KEYS)] == [KEYS]
        assert "item 1 of uris" in reply.text


async def test_the_last_text_sent_is_the_one_read_back(team_mind: TeamMind) -> None:
    # Given a text that two plugins stored
    note = {"uri": "note://1", "content": KEYS, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        await client.add_plugin("FileNames", semantic_types=["names"])
        await client.call(
            "ingest_documents", documents=[note], semantic_types=["names"]
        )

        # When a newer text reaches only one of them
        await client.call("ingest_documents", documents=[{**note, "content": WHALES}])

        # Then the newer text is read back
        whole = await client.call("get_full_document", uri="note://1")
        assert whole.text == WHALES


async def test_a_file_is_read_as_it_is_now(team_mind: TeamMind, notes: Path) -> None:
    # Given text sent in under a file's address to two plugins, and then the
    # file ingested by one of them
    page = notes / "a.md"
    page.write_text(WHALES)
    note = {"uri": page.as_uri(), "content": KEYS, "media_type": "text/markdown"}
    async with team_mind.server() as client:
        await client.add_plugin("FileNames", semantic_types=["names"])
        await client.call(
            "ingest_documents", documents=[note], semantic_types=["names"]
        )
        await client.ingest(page)

        # When the file changes and is read back
        page.write_text("Changed")
        whole = await client.call("get_full_document", uri=page.as_uri())

        # Then the reply holds the file's text of this moment
        assert whole.text == "Changed"


async def test_a_source_that_cannot_be_read_costs_no_text(
    team_mind: TeamMind, notes: Path, website: tuple[Path, str]
) -> None:
    # Given texts sent in under the addresses of a missing web page and of a file
    # that is not text
    _, address = website
    (notes / "photo.md").write_bytes(b"\xff\xfe")
    addresses = [f"{address}/page.md", (notes / "photo.md").as_uri()]
    async with team_mind.server() as client:
        for uri in addresses:
            note = {"uri": uri, "content": KEYS, "media_type": "text/markdown"}
            await client.call("ingest_documents", documents=[note])

            # When the address itself is ingested
            await client.call("ingest_documents", uris=[uri])

            # Then the text that was sent is still there
            whole = await client.call("get_full_document", uri=uri)
            assert whole.text == KEYS


async def test_a_retracted_passage_is_not_in_any_list(team_mind: TeamMind) -> None:
    # Given text sent in to two plugins, with one passage that has been retracted
    note = {
        "uri": "note://1",
        "content": f"{KEYS}\n\n{WHALES}",
        "media_type": "text/markdown",
    }
    async with team_mind.server() as client:
        await client.add_plugin("FileNames", semantic_types=["names"])
        await client.call(
            "ingest_documents", documents=[note], semantic_types=["names"]
        )
        [passage] = [r for r in await client.search(KEYS) if KEYS in str(r)]
        await client.rate(passage, 0, tombstone=True)

        # When the stored records are searched and listed
        lists = [
            await client.call("semantic_search", query=KEYS),
            await client.call("retrieve_documents", query_text=KEYS),
            await client.call("retrieve_documents", query_mode="weight"),
            await client.call("get_document_segments", uri="note://1"),
        ]

        # Then none of them shows the passage, and all show the other one
        for listed in lists:
            assert KEYS not in listed.text
            assert WHALES in listed.text


async def test_only_ingested_documents_can_be_read(
    team_mind: TeamMind, notes: Path, website: tuple[Path, str]
) -> None:
    # Given a file and a web page that exist but were never ingested
    folder, address = website
    (folder / "keys.md").write_text(KEYS)
    (notes / "keys.md").write_text(KEYS)
    async with team_mind.server() as client:
        for uri in ((notes / "keys.md").as_uri(), f"{address}/keys.md"):
            # When one is asked for by its address
            reply = await client.call("get_full_document", uri=uri)

            # Then the reply says so and holds none of its text
            assert reply.is_error
            assert "Nothing has been ingested" in reply.text
            assert KEYS not in reply.text
