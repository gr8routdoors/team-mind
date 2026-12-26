"""Tests for the conversions between file URIs and paths."""

import pathlib

import pytest

from team_mind_mcp.file_uris import (
    canonical_uri,
    enclosing_uris,
    path_from_uri,
    source_uri,
)
from team_mind_mcp.ingestion import IngestionPipeline, ResourceResolver
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.storage import StorageAdapter


@pytest.mark.parametrize(
    "uri", ["file:///docs/my%20caf%C3%A9.md", "file:///docs/my café.md"]
)
def test_both_spellings_name_the_same_path(uri):
    assert path_from_uri(uri) == pathlib.Path("/docs/my café.md")
    assert canonical_uri(uri) == "file:///docs/my%20caf%C3%A9.md"


@pytest.mark.parametrize(
    "uri",
    [
        "file:///docs/plain.md",
        "file:///docs/plain.md#chunk-0",
        "https://example.com/my page",
        "note://my note",
        "file://notes.md",
        "file://another-computer/my page.md",
        "note://[2026] plan",
        "file://[2026] plan",
    ],
)
def test_other_uris_keep_their_spelling(uri):
    assert canonical_uri(uri) == uri


def test_escaped_question_mark_and_hash_stay_in_the_name():
    path = pathlib.Path("/docs/why? c#.md")

    assert path_from_uri(path.as_uri()) == path
    assert canonical_uri(path.as_uri()) == path.as_uri()


def test_a_doubled_slash_does_not_become_a_host_name():
    assert canonical_uri("file:////docs/plain.md") == "file:///docs/plain.md"


@pytest.mark.parametrize("start", ["FILE:///", "file://localhost/", "file:/"])
def test_other_ways_to_start_a_file_uri_give_the_same_document(start):
    assert canonical_uri(f"{start}docs/plain.md") == "file:///docs/plain.md"


def test_a_name_in_another_encoding_stays_itself():
    assert canonical_uri("file:///caf%E9.md") == "file:///caf%E9.md"


def test_the_part_after_the_path_is_kept():
    assert canonical_uri("file:///my doc.md?v=1#a b") == "file:///my%20doc.md?v=1#a b"


@pytest.mark.parametrize(
    ("uri", "error"),
    [
        ("file://notes.md", ValueError),
        ("file:notes.md", FileNotFoundError),
        ("file://another-computer/etc", ValueError),
    ],
)
def test_a_file_uri_must_name_a_whole_path_on_this_computer(
    uri, error, tmp_path, monkeypatch
):
    # Even where the server's own folder holds a file of that name
    (tmp_path / "notes.md").write_text("Private")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(error):
        ResourceResolver.resolve([uri])


async def _ingest_with_declared_type(tmp_path, tenants):
    page = tmp_path / "my notes.data"
    page.write_text("Rotate the keys.")
    storage = StorageAdapter(str(tmp_path / "data.sqlite"))
    storage.initialize()
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])
    as_written = f"file://{page}#keys"
    await IngestionPipeline(registry, storage).ingest(
        [as_written], declared_media_types={as_written: "text/markdown"}
    )
    return storage, page


def test_every_path_to_a_file_gives_one_uri(tmp_path):
    # Given a file, and a linked folder that leads to it
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.md").write_text("A")
    (tmp_path / "link").symlink_to(folder)
    uri = (folder / "a.md").as_uri()

    # Then each path to it gives the same address
    for path in ("link/a.md", "folder/../folder/a.md", "link/../folder/a.md"):
        assert canonical_uri(f"{tmp_path.as_uri()}/{path}") == uri
    for named in ("folder", "link"):
        assert ResourceResolver.resolve([(tmp_path / named).as_uri()]) == [uri]

    # And a link to the file keeps its own name, if that tells how to read it
    link, latest = tmp_path / "b.txt", tmp_path / "latest"
    link.symlink_to(folder / "a.md")
    latest.symlink_to("link/a.md")
    assert canonical_uri(link.as_uri()) == link.as_uri()
    assert canonical_uri(latest.as_uri()) == uri


@pytest.mark.parametrize("path", ["circle/a.md", "circle", "a%00b/c.md"])
def test_a_path_that_leads_nowhere_keeps_its_uri(tmp_path, path):
    (tmp_path / "circle").symlink_to(tmp_path / "circle")
    uri = f"{tmp_path.as_uri()}/{path}"
    assert canonical_uri(uri) == uri


@pytest.mark.parametrize(
    ("uri", "whole"),
    [
        ("file:///a.md#chunk-0", "file:///a.md"),
        ("file:///a b.md?raw#part", "file:///a%20b.md"),
        ("file:///a%23b%3F.md", "file:///a%23b%3F.md"),
        ("https://example.com/a.md?v=2#part", "https://example.com/a.md?v=2"),
        ("http://[#part", "http://["),
        ("note://1#part", "note://1#part"),
    ],
)
def test_a_part_leads_to_the_whole_source(uri, whole):
    assert source_uri(uri) == whole


@pytest.mark.parametrize(
    ("uri", "enclosing"),
    [
        ("file:///a b.md#x#chunk-2", ["file:///a%20b.md#x", "file:///a%20b.md"]),
        ("https://a.org/#a#b", ["https://a.org/#a", "https://a.org/"]),
        ("file:///a.md?raw", ["file:///a.md"]),
        ("file:///a.md", []),
        ("note://1#x#chunk-2", []),
    ],
)
def test_a_part_is_in_everything_down_to_the_whole_source(uri, enclosing):
    assert enclosing_uris(uri) == [canonical_uri(uri), *enclosing]


@pytest.mark.asyncio
async def test_declared_type_follows_a_file_to_its_canonical_uri(tmp_path, tenants):
    # Given a file whose extension says nothing, and a declared type for it
    # When it is ingested under a URI of a part that is not spelled canonically
    storage, page = await _ingest_with_declared_type(tmp_path, tenants)

    # Then the declared type still routes it to the Markdown plugin
    assert storage.find_root_documents(page.as_uri())
