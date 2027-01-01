"""The examples in the plugin developer guide, run as they are printed there.

Each whole plugin is put in a module of its own and added to the real server. What
the guide leaves to the reader, such as fetching a file, is filled in by a subclass.
Examples of a few lines are only checked for their syntax.

Roadmap item: plugin developer guide.
"""

import os
import re
import textwrap
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeAlias

import pytest
from installation import Client, TeamMind

GUIDE = Path(__file__).parents[2] / (
    "agent-os/context/architecture/plugin-developer-guide.md"
)
READERS_PART = '''
from pathlib import Path
from urllib.request import urlopen


class Finished({plugin}):
    """The example, with the methods that the guide leaves to the reader."""

    def _is_relevant(self, uri):
        return uri.endswith(".md")

    def _fetch(self, uri):
        return urlopen(uri).read().decode()

    async def _run_audit(self, *what):
        with Path({log!r}).open("a") as log:
            log.write(repr(what) + "\\n")
'''

# What the guide's example of a tool with storage leaves out.
TOOL_IMPORTS = """
from mcp.types import TextContent, Tool
from team_mind_mcp.server import ToolProvider


"""
TOOL_REPLY = """\
        return [TextContent(type="text", text=results[0]["metadata"]["chunk"])]

    name = "tool_with_storage"

    def get_tools(self):
        schema = {"type": "object", "properties": {}}
        return [Tool(name="read_records", description="", inputSchema=schema)]
"""

# What the guide's examples for segments stand in: a plugin that stores each line.
SEGMENTS_PLUGIN = """
from team_mind_mcp.embedding import content_hash
from team_mind_mcp.ingestion import IngestionEvent
from team_mind_mcp.server import IngestProcessor, RecordTypeSpec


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
            content = self._fetch(uri)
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


@pytest.fixture
def log(tmp_path: Path) -> Path:
    path = tmp_path / "audits.txt"
    path.touch()
    return path


def audits(log: Path) -> str:
    """What the finished audit example wrote down."""
    return log.read_text()


# Takes an example and the name of its plugin, and returns an installation with it.
AddExample: TypeAlias = Callable[[str, str], TeamMind]


@pytest.fixture
def add_example(team_mind: TeamMind, tmp_path: Path, log: Path) -> AddExample:
    """Put an example in the module ``guide_example``, which the server can import."""
    folder = tmp_path / "guide"
    folder.mkdir()

    def add(code: str, plugin: str) -> TeamMind:
        readers_part = READERS_PART.format(plugin=plugin, log=str(log))
        (folder / "guide_example.py").write_text(code + readers_part)
        python_path = os.pathsep.join([str(folder), team_mind.env["PYTHONPATH"]])
        return replace(team_mind, env={**team_mind.env, "PYTHONPATH": python_path})

    return add


async def register(client: Client, **options: Any) -> None:
    """Add the finished example to the running server."""
    reply = await client.call(
        "register_plugin", module_path="guide_example.Finished", **options
    )
    assert not reply.is_error, reply.text


def test_every_python_example_is_valid_python() -> None:
    # Given every Python example in the guide
    code = all_examples()
    assert len(code) > 20

    # When each is compiled, on its own or as part of a method
    # Then none has a syntax error
    for example in code:
        method = "async def method(self):\n" + textwrap.indent(example, "    ")
        compile(method + "\n    pass", "guide", "exec")


async def test_the_tool_example_answers_calls(add_example: AddExample) -> None:
    # Given the example of a plugin with a tool
    [code, _judged_by_item] = examples("ToolProvider")
    team_mind = add_example(code, "MyPlugin")

    async with team_mind.server() as client:
        # When it is added and its tool is called
        await register(client)
        reply = await client.call("my_tool", query="anything")

        # Then it answers, and its record type can be discovered
        assert reply.text == "result"
        listed = await client.call("list_record_types")
        assert "my_data_type" in listed.text


async def test_the_storage_example_reads_what_is_stored(
    add_example: AddExample, notes: Path
) -> None:
    # Given the example of a tool that keeps the storage, finished with a reply
    [code] = [each for each in all_examples() if "class MyToolPlugin" in each]
    code = f"{TOOL_IMPORTS}{code}".replace("        ...\n", TOOL_REPLY)
    team_mind = add_example(code, "MyToolPlugin")
    (notes / "keys.md").write_text("Rotate the keys")

    async with team_mind.server() as client:
        await register(client)
        await client.ingest(notes / "keys.md")

        # When its tool is called
        reply = await client.call("read_records")

        # Then it finds the record
        assert reply.text == "Rotate the keys"


async def test_the_processor_example_stores_files(
    add_example: AddExample, notes: Path
) -> None:
    # Given the example of a processor, and a file for it
    [code] = examples("IngestProcessor")
    team_mind = add_example(code, "MyIngestionPlugin")
    (notes / "keys.md").write_text("Rotate the keys")

    async with team_mind.server() as client:
        await register(client, semantic_types=["*"])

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
    team_mind = add_example(code, "MyPlugin")
    for name in ("keys.md", "whales.md"):
        (notes / name).write_text(name)

    async with team_mind.server() as client:
        await register(client, semantic_types=["*"])

        # When one file is ingested as it is, and one with a reliability
        await client.ingest(notes / "keys.md")
        await client.ingest(notes / "whales.md", reliability_hint=0.9)

        # Then they start with the declared one and the given one
        found = await client.search("keys", plugins=["my_plugin"])
        scores = {each["metadata"]["content"]: each["usage_score"] for each in found}
        assert scores == {"keys.md": 0.7, "whales.md": 0.9}


@pytest.mark.parametrize(
    ("semantic_type", "is_heard"), [("architecture_docs", True), ("recipes", False)]
)
async def test_the_filter_example_hears_only_its_events(
    add_example: AddExample,
    notes: Path,
    log: Path,
    semantic_type: str,
    *,
    is_heard: bool,
) -> None:
    # Given the example of an observer with an event filter
    [code] = examples("Event subscriptions for observers")
    team_mind = add_example(code, "AuditPlugin")
    (notes / "keys.md").write_text("Rotate the keys")

    async with team_mind.server() as client:
        await register(client)

        # When a file of some semantic type is ingested
        await client.ingest(notes / "keys.md", semantic_types=[semantic_type])

    # Then the observer acts only on the type that it asks for
    assert ("keys.md" in audits(log)) == is_heard


async def test_the_segment_examples_keep_feedback_through_an_edit(
    add_example: AddExample, notes: Path
) -> None:
    # Given a plugin put together from the guide's examples for segments
    [write_source] = examples("Creating parents and segments")
    [keep_feedback] = examples("Keeping feedback when segments are replaced")
    before, after = keep_feedback.split("    ...\n")
    whole_step = before + textwrap.indent(write_source, "    ") + after
    code = SEGMENTS_PLUGIN + textwrap.indent(whole_step, " " * 12) + SEGMENTS_EVENTS
    team_mind = add_example(code, "Notebook")

    async with team_mind.server() as client:
        await register(client, semantic_types=["*"])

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
