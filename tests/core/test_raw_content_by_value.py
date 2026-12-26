"""
SPEC-012 / STORY-006: Raw content by-value ingestion.

A caller may supply raw content inline (by value) instead of a fetchable URI.
Decoding stays in the plugin; the framework only threads the inline content and
the declared media_type through the bundle. One test per acceptance criterion.
"""

import asyncio
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from team_mind_mcp.ingestion import IngestionBundle, IngestionEvent, IngestionPipeline
from team_mind_mcp.ingestion_plugin import IngestionPlugin
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.retrieval import DocumentRetrievalPlugin
from team_mind_mcp.server import IngestProcessor, MCPGateway, PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _TrackingProcessor(IngestProcessor):
    """Records every bundle it receives, for routing assertions."""

    def __init__(self, proc_name: str, media_types: list[str] | None = None):
        self._name = proc_name
        self._media_types = media_types
        self.received_bundles: list[IngestionBundle] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def supported_media_types(self) -> list[str] | None:
        return self._media_types

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        self.received_bundles.append(bundle)
        return [IngestionEvent(plugin=self.name, record_type="doc", uris=bundle.uris)]


def _markdown_gateway(
    tenants: TenantStorageManager,
) -> tuple[IngestionPlugin, StorageAdapter]:
    """A gateway wiring MarkdownPlugin as a wildcard processor for one tenant."""
    gateway = MCPGateway()
    storage = tenants.get_adapter("default")
    md = MarkdownPlugin(tenants)
    gateway.registry.register(md, semantic_types=["*"])
    plugin = IngestionPlugin(gateway.registry, storage=storage)
    return plugin, storage


def _uris_in_storage(storage: StorageAdapter) -> list[str]:
    with storage._conn:
        cursor = storage._conn.execute("SELECT uri FROM documents ORDER BY id")
        return [row[0] for row in cursor.fetchall()]


# ---------------------------------------------------------------------------
# AC-001: Inline content is processed without a fetch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac001_inline_content_processed_without_fetch(tenants) -> None:
    """AC-001: inline content on a non-fetchable uri is processed with no fetch."""
    # Given a non-fetchable uri carrying inline markdown content
    plugin, storage = _markdown_gateway(tenants)
    documents = [
        {
            "uri": "mem://note/1",
            "content": "Paragraph one.\n\nParagraph two.",
            "media_type": "text/markdown",
        }
    ]

    # When ingestion runs (reading is booby-trapped to prove that nothing is)
    def _explode(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("inline content must not trigger a network fetch")

    with patch("team_mind_mcp.markdown.read_source", _explode):
        response = await plugin.call_tool("ingest_documents", {"documents": documents})

    # Then the provided content is processed and a document is written for the uri
    assert "Stored 1 item." in response[0].text
    stored = _uris_in_storage(storage)
    assert "mem://note/1" in stored
    assert "mem://note/1#chunk-0" in stored
    assert "mem://note/1#chunk-1" in stored
    storage.close()


# ---------------------------------------------------------------------------
# AC-002: Content without media_type is rejected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac002_content_without_media_type_rejected(tenants) -> None:
    """AC-002: content present but no media_type is rejected; nothing is written."""
    # Given an inline item with content but no media_type
    plugin, storage = _markdown_gateway(tenants)
    documents = [{"uri": "mem://note/2", "content": "Some body text."}]

    # When ingestion runs
    response = await plugin.call_tool("ingest_documents", {"documents": documents})

    # Then the item is rejected with an error requiring media_type
    assert "media_type" in response[0].text
    # And nothing is written for that item
    assert _uris_in_storage(storage) == []
    storage.close()


# ---------------------------------------------------------------------------
# AC-003: Mixed batch of URI and inline items
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac003_mixed_batch_uri_and_inline(tmp_path, tenants) -> None:
    """AC-003: a URI-only item is fetched; an inline item uses provided content."""
    # Given one fetchable URI-only item and one inline item
    plugin, storage = _markdown_gateway(tenants)
    md_file = tmp_path / "on_disk.md"
    md_file.write_text("Disk paragraph.")
    inline_uri = "mem://note/3"

    # When ingestion runs over the mixed batch
    response = await plugin.call_tool(
        "ingest_documents",
        {
            "uris": [md_file.as_uri()],
            "documents": [
                {
                    "uri": inline_uri,
                    "content": "Inline paragraph.",
                    "media_type": "text/markdown",
                }
            ],
        },
    )

    # Then both items are processed (URI fetched from disk, inline used as-is)
    assert "Stored 2 items." in response[0].text
    stored = _uris_in_storage(storage)
    assert md_file.as_uri() in stored
    assert inline_uri in stored
    storage.close()


# ---------------------------------------------------------------------------
# AC-004: uri remains the identity key for inline content
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac004_uri_is_identity_key_for_inline(tenants) -> None:
    """AC-004: re-ingesting the same uri with new content updates, not duplicates."""
    # Given an inline item first ingested under mem://note/42
    plugin, storage = _markdown_gateway(tenants)
    uri = "mem://note/42"

    await plugin.call_tool(
        "ingest_documents",
        {
            "documents": [
                {"uri": uri, "content": "First.", "media_type": "text/markdown"}
            ]
        },
    )
    first_parents = [u for u in _uris_in_storage(storage) if u == uri]
    assert len(first_parents) == 1

    # When the same uri is ingested again with different content
    await plugin.call_tool(
        "ingest_documents",
        {
            "documents": [
                {"uri": uri, "content": "Second body.", "media_type": "text/markdown"}
            ]
        },
    )

    # Then idempotency keys on uri: the parent is updated, not duplicated
    parents = [u for u in _uris_in_storage(storage) if u == uri]
    assert len(parents) == 1
    # And the new content is what is stored
    with storage._conn:
        cursor = storage._conn.execute(
            "SELECT metadata FROM documents WHERE uri = ?", (f"{uri}#chunk-0",)
        )
        chunk_rows = cursor.fetchall()
    assert len(chunk_rows) == 1
    assert "Second body" in chunk_rows[0][0]
    storage.close()


# ---------------------------------------------------------------------------
# AC-005: media_type filtering still applies to inline content
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac005_media_type_filtering_applies_to_inline() -> None:
    """AC-005: only processors supporting the declared media_type receive inline content."""
    # Given a text/markdown processor and an application/json processor
    proc_md = _TrackingProcessor("md_proc", media_types=["text/markdown"])
    proc_json = _TrackingProcessor("json_proc", media_types=["application/json"])
    registry = PluginRegistry()
    registry.register(proc_md, semantic_types=["*"])
    registry.register(proc_json, semantic_types=["*"])
    pipeline = IngestionPipeline(registry)

    inline_uri = "mem://note/5"

    # When inline content declared as text/markdown is routed
    bundle = await pipeline.ingest(
        [inline_uri],
        semantic_types=["*"],
        contents={inline_uri: "hello"},
        declared_media_types={inline_uri: "text/markdown"},
    )

    # Then only the text/markdown processor receives it
    assert bundle is not None
    assert len(proc_md.received_bundles) == 1
    assert proc_md.received_bundles[0].uris == [inline_uri]
    assert proc_md.received_bundles[0].contents == {inline_uri: "hello"}
    # And the application/json-restricted processor does not
    assert len(proc_json.received_bundles) == 0


# ---------------------------------------------------------------------------
# Inline content is never lost without telling the caller
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_declared_media_type_ignores_case_and_parameters(tenants) -> None:
    # Given inline markdown whose media type carries a charset and capitals
    plugin, storage = _markdown_gateway(tenants)

    # When it is ingested
    await plugin.call_tool(
        "ingest_documents",
        {
            "documents": [
                {
                    "uri": "mem://note/6",
                    "content": "Body.",
                    "media_type": "Text/Markdown; charset=utf-8",
                }
            ]
        },
    )

    # Then the markdown processor stored it
    assert _uris_in_storage(storage) == ["mem://note/6", "mem://note/6#chunk-0"]
    storage.close()


@pytest.mark.asyncio
async def test_inline_content_nobody_accepts_is_reported(tenants) -> None:
    # Given one item a processor accepts and one that none accepts
    plugin, storage = _markdown_gateway(tenants)
    documents = [
        {"uri": "mem://ok", "content": "Body.", "media_type": "text/markdown"},
        {"uri": "mem://lost", "content": "<p>x</p>", "media_type": "text/html"},
    ]

    # When both are ingested
    response = await plugin.call_tool("ingest_documents", {"documents": documents})

    # Then the response counts only the accepted one and names the other
    assert "Stored 1 item." in response[0].text
    assert "Not stored" in response[0].text
    assert "mem://lost (no plugin is enabled for text/html without" in response[0].text
    storage.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(
            {
                "documents": [
                    {"uri": "mem://a", "content": "A", "media_type": "text/markdown"},
                    {"uri": "mem://a", "content": "B", "media_type": "text/markdown"},
                ]
            },
            id="two contents",
        ),
        pytest.param(
            {
                "uris": ["mem://a"],
                "documents": [
                    {"uri": "mem://a", "content": "A", "media_type": "text/markdown"}
                ],
            },
            id="content and reference",
        ),
        pytest.param(
            {
                "documents": [
                    {"uri": "mem://a", "content": text, "media_type": "text/markdown"}
                    for text in ("A", "B", "A")
                ]
            },
            id="the first content once more",
        ),
    ],
)
async def test_one_uri_with_two_sources_is_rejected(arguments, tenants) -> None:
    # Given one identity key with two different sources in one call
    plugin, storage = _markdown_gateway(tenants)

    # When it is ingested
    response = await plugin.call_tool("ingest_documents", arguments)

    # Then the call says which uri is ambiguous, and nothing is dropped silently
    assert "mem://a" in response[0].text
    assert "more than once" in response[0].text
    assert _uris_in_storage(storage) == []
    storage.close()


@pytest.mark.asyncio
async def test_rejected_items_do_not_stop_the_others(tmp_path, tenants) -> None:
    # Given an ambiguous item, a missing file and an unknown scheme, and one
    # item with nothing wrong
    plugin, storage = _markdown_gateway(tenants)
    markdown = "text/markdown"
    documents = [
        {"uri": "mem://twice", "content": "A", "media_type": markdown},
        {"uri": "mem://twice", "content": "B", "media_type": markdown},
        {"uri": "mem://good", "content": "Good.", "media_type": markdown},
    ]
    missing = (tmp_path / "missing.md").as_uri()

    # When they are ingested together
    [reply] = await plugin.call_tool(
        "ingest_documents",
        {"uris": [missing, "ftp://host/a.md"], "documents": documents},
    )

    # Then the good item is stored, and each of the others is named
    assert _uris_in_storage(storage) == ["mem://good", "mem://good#chunk-0"]
    assert "Stored 1 item." in reply.text
    assert "mem://twice (it is listed more than once" in reply.text
    assert f"{missing} (URI path does not exist" in reply.text
    assert "ftp://host/a.md (Unsupported URI schema" in reply.text
    storage.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad, named",
    [
        ({"documents": ["text"]}, "item 1 of documents ("),
        ({"documents": [{"content": "A", "media_type": "text/plain"}]}, "'uri'"),
        ({"documents": [{"uri": 7}]}, "uri: 7 is not of type 'string'"),
        ({"documents": [{"uri": ""}]}, "item 1 of documents (it has an empty uri"),
        ({"documents": [{"uri": "mem://a", "content": 7}]}, "content: 7 is not"),
        ({"documents": [{"uri": "mem://a", "contnt": "A"}]}, "'contnt' was unexpected"),
        ({"uris": [7], "documents": []}, "item 1 of uris (it has to be a string"),
        ({"uris": [""], "documents": []}, "item 1 of uris (it has to be a string"),
    ],
)
async def test_a_malformed_item_does_not_stop_the_others(bad, named, tenants) -> None:
    # Given an item that isn't what the tool asks for, and a good one
    plugin, storage = _markdown_gateway(tenants)
    good = {"uri": "mem://good", "content": "Good.", "media_type": "text/markdown"}
    arguments = bad | {"documents": [*bad["documents"], good]}

    # When they are ingested together
    [reply] = await plugin.call_tool("ingest_documents", arguments)

    # Then the good one is stored, and the other is named with the reason
    assert _uris_in_storage(storage) == ["mem://good", "mem://good#chunk-0"]
    assert named in reply.text
    storage.close()


@pytest.mark.asyncio
async def test_a_folder_that_cannot_be_listed_is_named(tmp_path, tenants) -> None:
    # Given a good text, and a folder that the server may not list
    plugin, storage = _markdown_gateway(tenants)
    good = {"uri": "mem://good", "content": "Good.", "media_type": "text/markdown"}

    # When they are ingested together
    with patch("pathlib.Path.iterdir", side_effect=PermissionError("No access")):
        [reply] = await plugin.call_tool(
            "ingest_documents", {"uris": [tmp_path.as_uri()], "documents": [good]}
        )

    # Then the good text is stored, and the folder is named with the reason
    assert _uris_in_storage(storage) == ["mem://good", "mem://good#chunk-0"]
    assert f"{tmp_path.as_uri()} (No access)" in reply.text
    storage.close()


@pytest.mark.asyncio
async def test_what_cannot_be_read_in_a_folder_costs_only_itself(
    tmp_path, tenants, monkeypatch
) -> None:
    # Given a folder with a file, a link to a name that no file can have, and a
    # subfolder that the server may not list
    plugin, storage = _markdown_gateway(tenants)
    good, broken, locked = (tmp_path / name for name in ("a.md", "b.md", "locked"))
    good.write_text("Good.")
    broken.symlink_to("long" * 100)
    locked.mkdir()
    scandir = os.scandir

    def refuse_locked(path):
        if Path(path) == locked:
            raise PermissionError(13, "No access", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refuse_locked)

    # When the folder is ingested
    [reply] = await plugin.call_tool("ingest_documents", {"uris": [tmp_path.as_uri()]})

    # Then the file is stored, and the other two are named with the reason
    uri = good.as_uri()
    assert _uris_in_storage(storage) == [uri, f"{uri}#chunk-0"]
    assert f"{broken.as_uri()} (" in reply.text
    assert f"{locked.as_uri()} ([Errno 13] No access" in reply.text

    # And a text sent in for something that can't be read is not called a failure
    sent = {"uri": broken.as_uri(), "content": "Sent.", "media_type": "text/markdown"}
    arguments = {"uris": [tmp_path.as_uri()], "documents": [sent]}
    for _ in range(2):
        [reply] = await plugin.call_tool("ingest_documents", arguments)
        assert broken.as_uri() not in reply.text
    storage.close()


@pytest.mark.asyncio
async def test_every_problem_is_named_when_nothing_can_be_stored(
    tmp_path, tenants
) -> None:
    # Given an untyped item and a missing file
    plugin, storage = _markdown_gateway(tenants)
    missing = (tmp_path / "missing.md").as_uri()

    # When they are ingested together
    [reply] = await plugin.call_tool(
        "ingest_documents",
        {"uris": [missing], "documents": [{"uri": "mem://untyped", "content": "A"}]},
    )

    # Then the reply names both
    assert "Nothing was stored." in reply.text
    assert missing in reply.text
    assert "mem://untyped" in reply.text
    storage.close()


@pytest.mark.asyncio
async def test_overlapping_references_ingest_a_file_once(tmp_path, tenants) -> None:
    # Given a directory listed together with a file inside it
    plugin, storage = _markdown_gateway(tenants)
    md_file = tmp_path / "a.md"
    md_file.write_text("One.\n\nTwo.")

    # When both references are ingested in one call
    await plugin.call_tool(
        "ingest_documents", {"uris": [tmp_path.as_uri(), md_file.as_uri()]}
    )

    # Then the file has one parent with its two chunks, and no empty twin
    uri = md_file.as_uri()
    assert _uris_in_storage(storage) == [uri, f"{uri}#chunk-0", f"{uri}#chunk-1"]
    storage.close()


def test_tool_schemas_have_no_top_level_combinator() -> None:
    # Given the ingestion tools (several model APIs refuse a tool whose input
    # schema has anyOf / oneOf / allOf at its root)
    tools = IngestionPlugin(PluginRegistry()).get_tools()

    # Then no tool uses one
    for tool in tools:
        assert not {"anyOf", "oneOf", "allOf"} & tool.inputSchema.keys(), tool.name


class _Replacer(_TrackingProcessor):
    """Replaces its record each time, and may keep a copy of the text in it."""

    def __init__(self, proc_name: str, keeps_text: bool = False):
        super().__init__(proc_name)
        self._keeps_text = keeps_text

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        for uri, text in bundle.contents.items():
            await asyncio.sleep(0)  # The other plugins start before this one stores.
            metadata = {"local_payload": text} if self._keeps_text else {}
            bundle.storage.delete_by_uri(uri, self.name, "note")
            bundle.storage.save_payload(uri, metadata, [0.0] * 768, self.name, "note")
        return []


@pytest.mark.parametrize(
    "processors",
    [[_Replacer("one")], [_Replacer("keeper", keeps_text=True), _Replacer("two")]],
    ids=["one plugin", "next to a plugin that keeps the text itself"],
)
@pytest.mark.asyncio
async def test_a_second_text_takes_the_place_of_the_first(tmp_path, processors) -> None:
    # Given plugins that replace what they stored each time
    storage = StorageAdapter(str(tmp_path / "db.sqlite"))
    storage.initialize()
    registry = PluginRegistry()
    for processor in processors:
        registry.register(processor, semantic_types=["*"])

    # When two texts are sent in for one address, one after the other
    for text in ("First.", "Second."):
        await IngestionPipeline(registry, storage=storage).ingest(
            ["note://1"],
            contents={"note://1": text},
            declared_media_types={"note://1": "text/plain"},
        )

    # Then the second one is kept
    assert set(storage.read_sent_texts("note://1").values()) == {"Second."}
    storage.close()


@pytest.mark.asyncio
async def test_inline_document_can_be_read_back(tenants) -> None:
    # Given an inline document under a uri that cannot be fetched
    plugin, storage = _markdown_gateway(tenants)
    await plugin.call_tool(
        "ingest_documents",
        {
            "documents": [
                {
                    "uri": "mem://note/7",
                    "content": "One.\n\nTwo.",
                    "media_type": "text/markdown",
                }
            ]
        },
    )

    # When its full document is requested
    response = await DocumentRetrievalPlugin(tenants, PluginRegistry()).call_tool(
        "get_full_document", {"uri": "mem://note/7"}
    )

    # Then the text comes back as it was sent, with no fetch
    assert response[0].text == "One.\n\nTwo."
    storage.close()
