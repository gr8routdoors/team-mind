"""The specs' own records of what is done: they agree, and each names its proof."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SPECS = ROOT / "agent-os" / "specs"
SPEC_FOLDERS = {folder.name[:8]: folder for folder in sorted(SPECS.glob("SPEC-*"))}

each_spec = pytest.mark.parametrize(
    "folder", SPEC_FOLDERS.values(), ids=SPEC_FOLDERS.keys()
)


def _entries(text: str, key: str) -> dict[str, str]:
    """Split YAML text into its entries like ``  STORY-001:`` at indent two."""
    parts = re.split(rf"(?m)^  ({key}-\d+):\n", text.split("\nverification:")[0])
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _field(entry: str, name: str) -> str:
    match = re.search(rf"(?m)^    {name}:(.*(?:\n      .*)*)", entry)
    assert match, f"no {name} in:\n{entry}"
    return match[1].strip()


def _index() -> dict[str, str]:
    return _entries((SPECS / "index.yml").read_text(encoding="utf-8"), "SPEC")


def _stories(folder: Path) -> dict[str, str]:
    return _entries((folder / "stories.yml").read_text(encoding="utf-8"), "STORY")


def test_the_index_lists_every_spec() -> None:
    assert SPEC_FOLDERS
    assert sorted(_index()) == list(SPEC_FOLDERS)


@each_spec
def test_a_spec_agrees_with_itself(folder: Path) -> None:
    """The README's table and the index say the same as stories.yml."""
    # Given the status of each story
    statuses = {
        story: _field(entry, "status") for story, entry in _stories(folder).items()
    }
    passing = list(statuses.values()).count("passing")

    # When the other two places are read
    readme = (folder / "README.md").read_text(encoding="utf-8")
    table = re.findall(r"(?m)^\| (STORY-\d+) \|.*\| (\w+) \|$", readme)
    spec = _index()[folder.name[:8]]

    # Then they give the same statuses and the same counts
    assert table == list(statuses.items())
    assert int(_field(spec, "stories")) == len(statuses)
    assert int(_field(spec, "stories_complete")) == passing
    assert (_field(spec, "status") == "complete") == (passing == len(statuses))


@each_spec
def test_a_passing_story_names_its_proof(folder: Path) -> None:
    """A story passes on tests that exist, or on a check of its documents."""
    for story, entry in _stories(folder).items():
        # Given a story that is marked as passing
        if _field(entry, "status") != "passing":
            continue

        # When its proof is read
        proof = re.sub(r"(?m)#.*", "", _field(entry, "verified_by"))
        tests = re.findall(r"\S+\.py", proof)

        # Then the tests are there, or it says when the documents were checked
        missing = [test for test in tests if not (ROOT / test).is_file()]
        assert not missing, f"{story} names tests that don't exist: {missing}"
        assert tests or re.search(r"\d{4}-\d\d-\d\d", proof), f"{story}: {proof}"
