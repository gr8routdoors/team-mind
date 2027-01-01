"""The examples in the plugin developer guide, run as they are printed there.

Each whole plugin passes the checks that Team Mind's own code passes, and is added to
the real server. Examples of a few lines are only checked for their syntax.

Roadmap item: plugin developer guide.
"""

import json
import os
import re
import subprocess
import sys
import textwrap
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeAlias

import pytest
from installation import Client, TeamMind

PROJECT = Path(__file__).parents[2]
GUIDE = PROJECT / "agent-os/context/architecture/plugin-developer-guide.md"

# The audit that the guide leaves to the reader: it writes down what to audit.
AUDIT = """

class Auditor(AuditPlugin):
    async def _run_audit(self, uris):
        with open({log!r}, "a") as log:
            log.write(repr(uris) + "\\n")
"""

# What the guide's examples for segments stand in: a plugin that stores each line.
SEGMENTS_PLUGIN = """
from team_mind_mcp.embedding import content_hash
from team_mind_mcp.file_uris import path_from_uri
from team_mind_mcp.plugins import IngestionEvent, IngestProcessor, RecordTypeSpec


class Notebook(IngestProcessor):
    name = "notebook"
    record_types = [
        RecordTypeSpec(
            name="document_source",
            description="A file",
            schema={"type": "object", "required": ["source_uri", "chunk_count"]},
        ),
        RecordTypeSpec(
            name="document_chunk",
            description="A line",
            schema={"type": "object", "required": ["chunk"]},
            embed_source=["chunk"],
        ),
    ]

    async def process_bundle(self, bundle):
        for uri in bundle.uris:
            content = path_from_uri(uri).read_text()
            source_hash = content_hash(content)
            chunks = content.splitlines()
"""
SEGMENTS_EVENTS = """
        return [
            IngestionEvent(
                plugin=self.name,
                record_type="document_chunk",
                uris=bundle.uris,
                doc_ids=segment_ids,
            )
        ]
"""


def examples(heading: str) -> list[str]:
    """The Python examples in one section of the guide."""
    sections = re.split(r"^##+ ", GUIDE.read_text(), flags=re.MULTILINE)
    [section] = [text for text in sections if text.startswith(heading)]
    return all_examples(section)


def all_examples(text: str | None = None) -> list[str]:
    """The Python examples in a text, or in the whole guide."""
    text = GUIDE.read_text() if text is None else text
    return re.findall(r"^```python\n(.*?)^```", text, re.MULTILINE | re.DOTALL)


def whole_plugins() -> list[str]:
    """The examples that hold a whole plugin, with everything it imports."""
    return [
        code
        for code in all_examples()
        if re.search(r"^from .*^class ", code, re.MULTILINE | re.DOTALL)
    ]


# Takes the code of an example, and returns an installation that can import it.
AddExample: TypeAlias = Callable[[str], TeamMind]


@pytest.fixture
def add_example(team_mind: TeamMind, tmp_path: Path) -> AddExample:
    """Put an example in the module ``guide_example``, which the server can import."""
    folder = tmp_path / "guide"
    folder.mkdir()

    def add(code: str) -> TeamMind:
        (folder / "guide_example.py").write_text(code)
        python_path = os.pathsep.join([str(folder), team_mind.env["PYTHONPATH"]])
        return replace(team_mind, env={**team_mind.env, "PYTHONPATH": python_path})

    return add


async def register(client: Client, plugin: str, **options: Any) -> None:
    """Add a plugin of the example to the running server."""
    reply = await client.call(
        "register_plugin", module_path=f"guide_example.{plugin}", **options
    )
    assert not reply.is_error, reply.text


def run_check(*command: str, code: str = "") -> None:
    """Run one of the tools that check the code, and expect no complaints."""
    checked = subprocess.run(
        [sys.executable, "-m", *command],
        input=code,
        capture_output=True,
        text=True,
        cwd=PROJECT,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_every_python_example_is_valid_python() -> None:
    # Given every Python example in the guide
    code = all_examples()
    assert len(code) > 20

    # When each is compiled, on its own or as part of a method
    # Then none has a syntax error
    for example in code:
        method = "async def method(self):\n" + textwrap.indent(example, "    ")
        compile(method + "\n    pass", "guide", "exec")


@pytest.mark.parametrize("ruff_check", [["check"], ["format", "--diff"]])
def test_the_whole_plugins_are_as_tidy_as_our_own_code(ruff_check: list[str]) -> None:
    # Given the examples that hold a whole plugin
    plugins = whole_plugins()
    assert len(plugins) > 5

    # When each is checked as a file of this project
    # Then Ruff has nothing to say
    for number, code in enumerate(plugins):
        file = f"src/example_{number}.py"
        run_check("ruff", *ruff_check, "--stdin-filename", file, "-", code=code)


def test_the_whole_plugins_have_strict_types(tmp_path: Path) -> None:
    # Given the examples that hold a whole plugin
    for number, code in enumerate(whole_plugins()):
        (tmp_path / f"example_{number}.py").write_text(code)
    settings = {"typeCheckingMode": "strict", "extraPaths": [str(PROJECT / "src")]}
    (tmp_path / "pyrightconfig.json").write_text(json.dumps(settings))

    # When their types are checked
    # Then Pyright has nothing to say
    run_check("pyright", "--project", str(tmp_path), "--pythonpath", sys.executable)


async def test_the_tool_example_answers_calls(add_example: AddExample) -> None:
    # Given the example of a plugin with a tool
    [code, _judged_by_item] = examples("ToolProvider")
    team_mind = add_example(code)

    async with team_mind.server() as client:
        # When it is added and its tool is called
        await register(client, "MyPlugin")
        reply = await client.call("my_tool", query="anything")

        # Then it answers, and its record type can be discovered
        assert reply.text == "You asked: anything"
        listed = await client.call("list_record_types")
        assert "my_data_type" in listed.text


async def test_the_storage_example_reads_what_is_stored(
    add_example: AddExample, notes: Path
) -> None:
    # Given the example of a tool that keeps the storage
    [code] = examples("Tenant Transparency")
    team_mind = add_example(code)
    (notes / "keys.md").write_text("Rotate the keys")

    async with team_mind.server() as client:
        await register(client, "MyToolPlugin")
        await client.ingest(notes / "keys.md")

        # When its tool is called
        reply = await client.call("list_top_uris")

        # Then it finds the record
        assert reply.text.startswith((notes / "keys.md").as_uri())


async def test_the_processor_example_stores_files(
    add_example: AddExample, notes: Path
) -> None:
    # Given the example of a processor, and a file for it
    [code] = examples("IngestProcessor")
    team_mind = add_example(code)
    (notes / "keys.md").write_text("Rotate the keys")

    async with team_mind.server() as client:
        await register(client, "MyIngestionPlugin", semantic_types=["*"])

        # When a file and a text are ingested
        await client.ingest(notes / "keys.md")
        text = {
            "uri": "note://whales.md",
            "content": "Whales sing",
            "media_type": "text/markdown",
        }
        await client.call("ingest_documents", documents=[text])

        # Then both are stored
        found = await client.search("keys", plugins=["my_ingestion_plugin"])
        summaries = {each["metadata"]["summary"] for each in found}
        assert summaries == {"Rotate the keys", "Whales sing"}

        # And an edit replaces what was stored
        (notes / "keys.md").write_text("Burn the keys")
        await client.ingest(notes / "keys.md")
        found = await client.search("keys", plugins=["my_ingestion_plugin"])
        assert {each["metadata"]["summary"] for each in found} == {
            "Burn the keys",
            "Whales sing",
        }


async def test_the_reliability_example_seeds_the_score(
    add_example: AddExample, notes: Path
) -> None:
    # Given the example of a processor that declares a reliability
    [code] = examples("How to implement it in your plugin")
    team_mind = add_example(code)
    for name in ("keys.md", "whales.md"):
        (notes / name).write_text(name)

    async with team_mind.server() as client:
        await register(client, "MyPlugin", semantic_types=["*"])

        # When one file is ingested as it is, and one with a reliability
        await client.ingest(notes / "keys.md")
        await client.ingest(notes / "whales.md", reliability_hint=0.9)

        # Then they start with the declared one and the given one
        found = await client.search("keys", plugins=["my_plugin"])
        scores = {each["metadata"]["content"]: each["usage_score"] for each in found}
        assert scores == {"keys.md": 0.7, "whales.md": 0.9}


async def test_the_observer_example_can_be_added(add_example: AddExample) -> None:
    # Given the example of an observer
    [code, _event] = examples("IngestObserver")
    team_mind = add_example(code)

    # When it is added to the server
    # Then it is accepted
    async with team_mind.server() as client:
        await register(client, "AuditPlugin")


@pytest.mark.parametrize(
    ("semantic_type", "is_heard"), [("architecture_docs", True), ("recipes", False)]
)
async def test_the_filter_example_hears_only_its_events(
    add_example: AddExample,
    notes: Path,
    tmp_path: Path,
    semantic_type: str,
    *,
    is_heard: bool,
) -> None:
    # Given the example of an observer with an event filter
    [code] = examples("Event subscriptions for observers")
    log = tmp_path / "audits.txt"
    log.touch()
    team_mind = add_example(code + AUDIT.format(log=str(log)))
    (notes / "keys.md").write_text("Rotate the keys")

    async with team_mind.server() as client:
        await register(client, "Auditor")

        # When a file of some semantic type is ingested
        await client.ingest(notes / "keys.md", semantic_types=[semantic_type])

    # Then the observer acts only on the type that it asks for
    assert ("keys.md" in log.read_text()) == is_heard


async def test_the_segment_examples_keep_feedback_through_an_edit(
    add_example: AddExample, notes: Path
) -> None:
    # Given a plugin put together from the guide's examples for segments
    [write_source] = examples("Creating parents and segments")
    [keep_feedback] = examples("Keeping feedback when segments are replaced")
    before, after = keep_feedback.split("    ...\n")
    whole_step = before + textwrap.indent(write_source, "    ") + after
    code = SEGMENTS_PLUGIN + textwrap.indent(whole_step, " " * 12) + SEGMENTS_EVENTS
    team_mind = add_example(code)

    async with team_mind.server() as client:
        await register(client, "Notebook", semantic_types=["*"])

        # And a file with a rated line and a hidden one
        (notes / "log.md").write_text("Rotate the keys\nEat the lunch")
        await client.ingest(notes / "log.md")
        found = await client.search("keys", plugins=["notebook"])
        records = {each["metadata"]["chunk"]: each for each in found}
        await client.rate(records["Rotate the keys"], 4)
        await client.rate(records["Eat the lunch"], -1, tombstone=True, reason="Old")

        # When a line is added above them
        (notes / "log.md").write_text("Hello\nRotate the keys\nEat the lunch")
        await client.ingest(notes / "log.md")

        # Then the rating is kept, and the hidden line stays hidden
        found = await client.search("keys", plugins=["notebook"])
        scores = {each["metadata"]["chunk"]: each["usage_score"] for each in found}
        assert scores == {"Hello": 0.0, "Rotate the keys": 4.0}
