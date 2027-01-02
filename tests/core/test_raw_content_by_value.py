"""
SPEC-012 / STORY-006: Raw content by-value ingestion.

A caller can send in a text itself, in place of a URI to read it from. Each item that
can't be stored is named with the reason, and doesn't stop the others.
"""

import os
from pathlib import Path
from typing import Any

import pytest
from files import write_file
from ingesting import ingest
from looking_inside import NOTHING, count_parts, read_records
from stand_ins import StandInProcessor
from tool_calls import ask_for_text

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.ingestion_plugin import IngestionPlugin
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.storage import Storage
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore


@pytest.fixture
def ingestion(
    registry: PluginRegistry,
    storage: Storage,
    markdown: MarkdownPlugin,
) -> IngestionPlugin:
    """The plugin with the ingestion tools, next to the Markdown plugin."""
    del markdown
    return IngestionPlugin(registry, storage=storage)


def inline(
    uri: str, content: str, media_type: str = "text/markdown"
) -> dict[str, object]:
    """An item for ``ingest_documents`` that brings its text."""
    return {"uri": uri, "content": content, "media_type": media_type}


GOOD = inline("mem://good", "Good.")


def read_uris(records: SqliteRecordStore) -> list[str]:
    return [record.uri for record in read_records(records)]


def read_chunks(records: SqliteRecordStore) -> dict[str, str]:
    """The text of each chunk, by its URI."""
    chunks = read_records(records, "markdown_chunk")
    return {chunk.uri: chunk.metadata["chunk"] for chunk in chunks}


# --- The acceptance criteria ---


async def test_an_inline_text_is_stored_and_read_back_without_a_fetch(
    records: SqliteRecordStore,
    ingestion: IngestionPlugin,
    registry: PluginRegistry,
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-001: Inline content is processed without a fetch"""

    # Given a text under a URI that can't be fetched, and a trap for trying to
    async def refuse(uri: str, **_options: object) -> str:
        raise AssertionError(f"{uri} was fetched")

    monkeypatch.setattr("team_mind_mcp.markdown.read_source", refuse)
    text = "Paragraph one.\n\nParagraph two."

    # When it is ingested
    reply = await ask_for_text(
        ingestion, "ingest_documents", documents=[inline("mem://note/1", text)]
    )

    # Then it is stored
    assert reply == "Stored 1 item."
    assert read_uris(records)[0] == "mem://note/1"
    assert read_chunks(records) == {
        "mem://note/1#chunk-0": "Paragraph one.",
        "mem://note/1#chunk-1": "Paragraph two.",
    }

    # And it can be read back as it was sent
    retrieval = DocumentRetrievalPlugin(storage, registry)
    found = await ask_for_text(retrieval, "get_full_document", uri="mem://note/1")
    assert found == text

    # And also once its plugin is gone, when the record comes with it
    retrieval = DocumentRetrievalPlugin(storage, PluginRegistry())
    first, _record = await retrieval.call_tool(
        "get_full_document", {"uri": "mem://note/1"}
    )
    assert first.text == text


async def test_every_problem_is_named_when_nothing_can_be_stored(
    records: SqliteRecordStore, ingestion: IngestionPlugin, tmp_path: Path
) -> None:
    """AC-002: Content without media_type is rejected"""
    # Given a text without a media type, and a missing file
    missing = (tmp_path / "missing.md").as_uri()

    # When they are ingested together
    reply = await ask_for_text(
        ingestion,
        "ingest_documents",
        uris=[missing],
        documents=[{"uri": "mem://untyped", "content": "Some body text."}],
    )

    # Then the reply names both with the reason, and nothing is stored
    assert reply == (
        "Nothing was stored. Not stored: "
        "mem://untyped (media_type is required with inline content); "
        f"{missing} (URI path does not exist: {missing})."
    )
    assert count_parts(records) == NOTHING


async def test_a_file_and_an_inline_text_can_be_ingested_together(
    records: SqliteRecordStore, ingestion: IngestionPlugin, page: Path
) -> None:
    """AC-003: Mixed batch of URI and inline items"""
    # Given a file, and a text that is sent in
    file = write_file(page, "From the file.")
    text = inline("mem://note/3", "Sent in.")

    # When they are ingested together
    reply = await ask_for_text(
        ingestion, "ingest_documents", uris=[file], documents=[text]
    )

    # Then the one is read, and the other is used as it is
    assert reply == "Stored 2 items."
    assert read_chunks(records) == {
        f"{file}#chunk-0": "From the file.",
        "mem://note/3#chunk-0": "Sent in.",
    }


async def test_a_text_takes_the_place_of_the_earlier_one_with_its_uri(
    records: SqliteRecordStore, ingestion: IngestionPlugin
) -> None:
    """AC-004: uri remains the identity key for inline content"""
    # Given a text that was sent in
    uri = "mem://note/42"
    first = inline(uri, "First.")
    await ask_for_text(ingestion, "ingest_documents", documents=[first])
    assert read_uris(records) == [uri, f"{uri}#chunk-0"]

    # When another one is sent in with the same URI
    second = inline(uri, "Second body.")
    await ask_for_text(ingestion, "ingest_documents", documents=[second])

    # Then only that one is stored
    assert read_uris(records) == [uri, f"{uri}#chunk-0"]
    assert read_chunks(records) == {f"{uri}#chunk-0": "Second body."}


async def test_only_processors_for_its_media_type_receive_an_inline_text(
    registry: PluginRegistry, pipeline: IngestionPipeline
) -> None:
    """AC-005: media_type filtering still applies to inline content"""
    # Given a processor for Markdown, and one for JSON
    for_markdown = StandInProcessor("markdown", media_types=["text/markdown"])
    for_json = StandInProcessor("json", media_types=["application/json"])
    for processor in (for_markdown, for_json):
        registry.register(processor, semantic_types=["*"])

    # When a Markdown text is sent in
    await ingest(pipeline, sent={"mem://note/5": "hello"})

    # Then only the first processor receives it
    [received] = for_markdown.received
    assert received.uris == ["mem://note/5"]
    assert received.contents == {"mem://note/5": "hello"}
    assert for_json.received == []


# --- A text is never lost without telling the caller ---


async def test_a_declared_media_type_ignores_case_and_parameters(
    records: SqliteRecordStore, ingestion: IngestionPlugin
) -> None:
    # Given Markdown whose media type has capitals and a charset
    text = inline("mem://note/6", "Body.", "Text/Markdown; charset=utf-8")

    # When it is ingested, then it is stored as Markdown
    await ask_for_text(ingestion, "ingest_documents", documents=[text])
    assert [record.media_type for record in read_records(records)] == [
        "text/markdown",
        "text/markdown",
    ]


async def test_a_text_that_no_plugin_takes_is_named(
    records: SqliteRecordStore, ingestion: IngestionPlugin
) -> None:
    # Given a text that a plugin takes, and one that none does
    lost = inline("mem://lost", "<p>x</p>", "text/html")

    # When both are ingested
    reply = await ask_for_text(ingestion, "ingest_documents", documents=[GOOD, lost])

    # Then only the first is stored, and the reply names the other
    assert reply == (
        "Stored 1 item. Not stored: mem://lost "
        "(no plugin is enabled for text/html without a semantic type)."
    )
    assert read_uris(records) == ["mem://good", "mem://good#chunk-0"]


@pytest.mark.parametrize(
    "items",
    [
        pytest.param(
            {"documents": [inline("mem://a", "A"), inline("mem://a", "B")]},
            id="two texts",
        ),
        pytest.param(
            {"uris": ["mem://a"], "documents": [inline("mem://a", "A")]},
            id="a text and a reference",
        ),
        pytest.param(
            {"documents": [inline("mem://a", text) for text in ("A", "B", "A")]},
            id="the first text once more",
        ),
    ],
)
async def test_one_uri_with_two_sources_is_rejected(
    records: SqliteRecordStore, ingestion: IngestionPlugin, items: dict[str, Any]
) -> None:
    # Given one URI with two different sources in one call
    # When they are ingested
    reply = await ask_for_text(ingestion, "ingest_documents", **items)

    # Then the reply says which URI is ambiguous, and neither source is stored
    assert "mem://a (it is listed more than once with different sources" in reply
    assert count_parts(records) == NOTHING


async def test_rejected_items_do_not_stop_the_others(
    records: SqliteRecordStore, ingestion: IngestionPlugin, tmp_path: Path
) -> None:
    # Given an ambiguous item, a missing file, an unknown scheme, and a good item
    missing = (tmp_path / "missing.md").as_uri()
    twice = [inline("mem://twice", "A"), inline("mem://twice", "B")]

    # When they are ingested together
    reply = await ask_for_text(
        ingestion,
        "ingest_documents",
        uris=[missing, "ftp://host/a.md"],
        documents=[*twice, GOOD],
    )

    # Then the good item is stored, and each of the others is named
    assert read_uris(records) == ["mem://good", "mem://good#chunk-0"]
    assert reply.startswith("Stored 1 item. Not stored: ")
    assert "mem://twice (it is listed more than once" in reply
    assert f"{missing} (URI path does not exist" in reply
    assert "ftp://host/a.md (Unsupported URI schema" in reply


@pytest.mark.parametrize(
    ("kind", "item", "named"),
    [
        ("documents", "text", "item 1 of documents ("),
        ("documents", {"content": "A", "media_type": "text/plain"}, "'uri'"),
        ("documents", {"uri": 7}, "uri: 7 is not of type 'string'"),
        ("documents", {"uri": ""}, "item 1 of documents (it has an empty uri"),
        ("documents", {"uri": "mem://a", "content": 7}, "content: 7 is not"),
        ("documents", {"uri": "mem://a", "contnt": "A"}, "'contnt' was unexpected"),
        ("uris", 7, "item 1 of uris (it has to be a string"),
        ("uris", "", "item 1 of uris (it has to be a string"),
    ],
)
async def test_a_malformed_item_does_not_stop_the_others(
    records: SqliteRecordStore,
    ingestion: IngestionPlugin,
    kind: str,
    item: object,
    named: str,
) -> None:
    # Given an item that isn't what the tool asks for, and a good one
    items: dict[str, list[object]] = {"uris": [], "documents": []}
    items[kind].append(item)
    items["documents"].append(GOOD)

    # When they are ingested together
    reply = await ask_for_text(ingestion, "ingest_documents", **items)

    # Then the good one is stored, and the other is named with the reason
    assert read_uris(records) == ["mem://good", "mem://good#chunk-0"]
    assert named in reply


async def test_a_folder_that_cannot_be_listed_is_named(
    records: SqliteRecordStore,
    ingestion: IngestionPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a good text, and a folder that the server may not list
    def refuse(_folder: Path) -> None:
        raise PermissionError("No access")

    monkeypatch.setattr(Path, "iterdir", refuse)

    # When they are ingested together
    folder = tmp_path.as_uri()
    reply = await ask_for_text(
        ingestion, "ingest_documents", uris=[folder], documents=[GOOD]
    )

    # Then the good text is stored, and the folder is named with the reason
    assert read_uris(records) == ["mem://good", "mem://good#chunk-0"]
    assert reply == f"Stored 1 item. Not stored: {folder} (No access)."


async def test_what_cannot_be_read_in_a_folder_costs_only_itself(
    records: SqliteRecordStore,
    ingestion: IngestionPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a folder with a file, a link to a name that no file can have, and a
    # subfolder that the server may not list
    good = write_file(tmp_path / "a.md", "Good.")
    broken, locked = tmp_path / "b.md", tmp_path / "locked"
    broken.symlink_to("long" * 100)
    locked.mkdir()
    scandir = os.scandir

    def refuse_locked(path: str | Path) -> object:
        if Path(path) == locked:
            raise PermissionError(13, "No access", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refuse_locked)

    # When the folder is ingested
    folder = tmp_path.as_uri()
    reply = await ask_for_text(ingestion, "ingest_documents", uris=[folder])

    # Then the file is stored, and the other two are named with the reason
    assert read_uris(records) == [good, f"{good}#chunk-0"]
    assert f"{broken.as_uri()} (" in reply
    assert f"{locked.as_uri()} ([Errno 13] No access" in reply

    # And a text sent in for something that can't be read is not called a failure
    sent = inline(broken.as_uri(), "Sent.")
    for _ in ("new", "unchanged"):
        reply = await ask_for_text(
            ingestion, "ingest_documents", uris=[folder], documents=[sent]
        )
        assert broken.as_uri() not in reply
    assert read_chunks(records)[f"{broken.as_uri()}#chunk-0"] == "Sent."


async def test_a_file_that_is_listed_twice_is_stored_once(
    records: SqliteRecordStore, ingestion: IngestionPlugin, page: Path
) -> None:
    # Given a file with two paragraphs
    uri = write_file(page, "One.\n\nTwo.")

    # When it is ingested together with its folder
    uris = [page.parent.as_uri(), uri]
    await ask_for_text(ingestion, "ingest_documents", uris=uris)

    # Then it has one parent with its two chunks, and no empty twin
    assert read_uris(records) == [uri, f"{uri}#chunk-0", f"{uri}#chunk-1"]


def test_the_tools_ask_for_no_choice_between_schemas(
    ingestion: IngestionPlugin,
) -> None:
    # Several model APIs refuse a tool whose schema has one of these at its root.
    for tool in ingestion.get_tools():
        assert not {"anyOf", "oneOf", "allOf"} & tool.inputSchema.keys(), tool.name
