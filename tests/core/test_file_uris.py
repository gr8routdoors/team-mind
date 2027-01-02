"""Tests for the conversions between file URIs and paths."""

import re
from pathlib import Path

import pytest
from files import write_file
from looking_inside import read_records

from team_mind_mcp.file_uris import (
    addresses_to_try,
    canonical_uri,
    path_from_uri,
    source_uri,
)
from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.sources import sources_at
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore


@pytest.mark.parametrize(
    "uri", ["file:///docs/my%20caf%C3%A9.md", "file:///docs/my café.md"]
)
def test_both_spellings_name_the_same_path(uri: str) -> None:
    assert path_from_uri(uri) == Path("/docs/my café.md")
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
def test_other_uris_keep_their_spelling(uri: str) -> None:
    assert canonical_uri(uri) == uri


def test_escaped_question_mark_and_hash_stay_in_the_name() -> None:
    path = Path("/docs/why? c#.md")

    assert path_from_uri(path.as_uri()) == path
    assert canonical_uri(path.as_uri()) == path.as_uri()


def test_a_doubled_slash_does_not_become_a_host_name() -> None:
    assert path_from_uri("file:////docs/plain.md") == Path("/docs/plain.md")
    assert canonical_uri("file:////docs/plain.md") == "file:///docs/plain.md"


@pytest.mark.parametrize("start", ["FILE:///", "file://localhost/", "file:/"])
def test_other_ways_to_start_a_file_uri_give_the_same_document(start: str) -> None:
    assert canonical_uri(f"{start}docs/plain.md") == "file:///docs/plain.md"


def test_a_name_in_another_encoding_stays_itself() -> None:
    assert canonical_uri("file:///caf%E9.md") == "file:///caf%E9.md"


def test_the_part_after_the_path_is_kept() -> None:
    assert canonical_uri("file:///my doc.md?v=1#a b") == "file:///my%20doc.md?v=1#a b"


@pytest.mark.parametrize(
    ("uri", "error", "reason"),
    [
        ("file://notes.md", ValueError, "Not a path on this computer"),
        ("file://another-computer/etc", ValueError, "Not a path on this computer"),
        ("file:notes.md", FileNotFoundError, "URI path does not exist"),
    ],
)
def test_a_file_uri_must_name_a_whole_path_on_this_computer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    uri: str,
    error: type[Exception],
    reason: str,
) -> None:
    # Given a file of that name in the server's own folder
    write_file(tmp_path / "notes.md", "Private")
    monkeypatch.chdir(tmp_path)

    # When a URI doesn't give the whole path to it, then it is refused
    with pytest.raises(error, match=f"{reason}: {re.escape(uri)}"):
        sources_at(uri)


def test_every_path_to_a_file_gives_one_uri(tmp_path: Path) -> None:
    # Given a file, and a linked folder that leads to it
    folder = tmp_path / "folder"
    folder.mkdir()
    uri = write_file(folder / "a.md", "A")
    (tmp_path / "link").symlink_to(folder)

    # When it is named by any path to it, then that gives the same address
    for path in ("link/a.md", "folder/../folder/a.md", "link/../folder/a.md"):
        assert canonical_uri(f"{tmp_path.as_uri()}/{path}") == uri
    for named in ("folder", "link"):
        assert sources_at((tmp_path / named).as_uri()) == ([uri], {})

    # And a link to the file keeps its own name
    link = tmp_path / "b.txt"
    link.symlink_to(folder / "a.md")
    assert canonical_uri(link.as_uri()) == link.as_uri()


@pytest.mark.parametrize("path", ["circle/a.md", "circle", "a%00b/c.md"])
def test_a_path_that_leads_nowhere_keeps_its_uri(tmp_path: Path, path: str) -> None:
    # Given a link that leads to itself
    (tmp_path / "circle").symlink_to(tmp_path / "circle")

    # When a path goes through it, or can't exist, then its URI stays as it is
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
def test_a_part_leads_to_the_whole_source(uri: str, whole: str) -> None:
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
def test_a_part_is_in_everything_down_to_the_whole_source(
    uri: str, enclosing: list[str]
) -> None:
    spellings, *wider = addresses_to_try(uri)
    assert spellings == list(dict.fromkeys([canonical_uri(uri), uri]))
    assert wider == [[address] for address in enclosing]


@pytest.mark.usefixtures("markdown")
async def test_a_declared_type_follows_a_file_to_its_canonical_uri(
    tmp_path: Path, records: SqliteRecordStore, pipeline: IngestionPipeline
) -> None:
    # Given a file whose extension says nothing
    page = tmp_path / "my notes.data"
    uri = write_file(page, "Rotate the keys.")

    # When it is ingested with a declared type, under a part of it and unescaped
    as_written = f"file://{page}#keys"
    await pipeline.ingest(
        [as_written], declared_media_types={as_written: "text/markdown"}
    )

    # Then the type still leads it to the Markdown plugin, under its own address
    [document] = read_records(records, "markdown_source")
    assert (document.uri, document.media_type) == (uri, "text/markdown")
