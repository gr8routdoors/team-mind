"""
SPEC-008 / STORY-002: Supported Media Types on IngestProcessor

How the type of a file is told, and which files fit the types a processor supports.
"""

import pytest

from team_mind_mcp.media_types import filter_uris_by_media_type, get_media_type


@pytest.mark.parametrize(
    ("uri", "media_type"),
    [
        ("file:///notes.md", "text/markdown"),
        ("file:///readme.txt", "text/plain"),
        ("file:///settings.json", "application/json"),
        ("file:///App.java", "text/x-java"),
        ("file:///run.py", "text/x-python"),
        ("file:///export.xml", "application/xml"),
        ("file:///app.yaml", "application/x-yaml"),
        ("file:///app.yml", "application/x-yaml"),
        ("file:///report.csv", "text/csv"),
        ("file:///docs.md/NOTES.TXT", "text/plain"),
        ("http://example.com/docs/guide.md", "text/markdown"),
        ("http://example.com/endpoint", "application/octet-stream"),
        ("file:///no_extension", "application/octet-stream"),
        ("file:///something.unknown", "application/octet-stream"),
    ],
)
def test_the_extension_tells_the_media_type(uri: str, media_type: str) -> None:
    assert get_media_type(uri) == media_type


PAGE, DATA, TEXT, CODE = FILES = [
    "file:///z_page.md",
    "file:///data.json",
    "file:///a_text.txt",
    "file:///code.py",
]


@pytest.mark.parametrize(
    ("supported", "kept"),
    [
        pytest.param(None, FILES, id="AC-001 all by default"),
        pytest.param([], [], id="none"),
        pytest.param(
            ["text/plain", "text/markdown"], [PAGE, TEXT], id="AC-002 those declared"
        ),
        pytest.param(["text/*"], [PAGE, TEXT, CODE], id="a family of types"),
        pytest.param(["*/*"], FILES, id="every family"),
        pytest.param(["*"], FILES, id="everything"),
    ],
)
def test_files_of_a_supported_type_are_kept_in_order(
    supported: list[str] | None, kept: list[str]
) -> None:
    assert filter_uris_by_media_type(FILES, supported) == kept
    assert filter_uris_by_media_type([], supported) == []
