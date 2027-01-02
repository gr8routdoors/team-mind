"""
SPEC-013 / STORY-004: Store a Source with One Call

What a plugin gets from ``store_sources`` whatever its sources look like. How a new
version replaces the old one is tested with the Markdown plugin, which uses it too.
"""

from collections.abc import Sequence

import pytest
from ingesting import ingest
from stored import hide, rate, read_records, read_weight

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionEvent,
    IngestProcessor,
    RecordTypeSpec,
)
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.source_records import (
    ParsedSegment,
    ParsedSource,
    ReadSource,
    StoredSources,
    store_sources,
)
from team_mind_mcp.storage import StorageAdapter

LIST = "list://groceries"
OTHER = "list://tools"


async def refuse_to_read(uri: str) -> str:
    raise OSError(f"{uri} is out of reach")


def parse_list(uri: str, text: str) -> ParsedSource:
    """Make an item of each line, or a heading of one that starts with a hash."""
    segments = [
        ParsedSegment(
            uri=f"{uri}#{number}",
            record_type="heading" if line.startswith("#") else "item",
            payload={"text": line},
        )
        for number, line in enumerate(text.splitlines())
    ]
    title: JsonObject = {} if text == "untitled" else {"title": uri}
    return ParsedSource(payload=title, segments=segments)


def text_type(name: str, *, embed_source: list[str] | None = None) -> RecordTypeSpec:
    schema = {"type": "object", "properties": {"text": {"type": "string"}}}
    return RecordTypeSpec(name, f"A {name}.", schema, embed_source=embed_source)


class ListPlugin(IngestProcessor):
    """Stores lists, of which only the items can be searched."""

    def __init__(self, read: ReadSource = refuse_to_read) -> None:
        self._read = read

    @property
    def name(self) -> str:
        return "lists"

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        schema = {"type": "object", "required": ["title"]}
        return [
            RecordTypeSpec("list", "A list.", schema),
            text_type("heading"),
            text_type("item", embed_source=["text"]),
        ]

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        stored = await self.store(bundle)
        return stored.events()

    async def store(self, bundle: IngestionBundle) -> StoredSources:
        return await store_sources(
            bundle, self, document_type="list", read=self._read, parse=parse_list
        )


class ForgetfulPlugin(ListPlugin):
    """Forgot to declare what its items are."""

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return super().record_types[:2]


@pytest.fixture
def lists(registry: PluginRegistry) -> ListPlugin:
    plugin = ListPlugin()
    registry.register(plugin, semantic_types=["*"])
    return plugin


@pytest.mark.usefixtures("lists")
async def test_an_event_for_each_type_names_the_new_records(
    storage: StorageAdapter, pipeline: IngestionPipeline
) -> None:
    # Given two lists, of which one has a heading
    # When they are ingested
    bundle = await ingest(pipeline, sent={LIST: "# Fruit\napples", OTHER: "saw"})

    # Then there is an event for each type, with its records from both
    events = {event.record_type: event for event in bundle.events}
    assert {name: event.uris for name, event in events.items()} == {
        "list": [LIST, OTHER],
        "heading": [LIST, OTHER],
        "item": [LIST, OTHER],
    }
    assert {name: event.doc_ids for name, event in events.items()} == {
        name: [record.id for record in read_records(storage, name)] for name in events
    }


@pytest.mark.usefixtures("lists")
async def test_a_type_without_new_records_is_named_too(
    storage: StorageAdapter, pipeline: IngestionPipeline
) -> None:
    # Given a stored list
    await ingest(pipeline, sent={LIST: "apples"})

    # When it is emptied
    bundle = await ingest(pipeline, sent={LIST: ""})

    # Then whoever watches its items hears of it, since they are gone
    assert read_records(storage, "item") == []
    [event] = [event for event in bundle.events if event.record_type == "item"]
    assert (event.uris, event.doc_ids) == ([LIST], [])


@pytest.mark.usefixtures("lists")
async def test_a_segment_without_a_text_to_search_is_found_by_all_of_it(
    storage: StorageAdapter, pipeline: IngestionPipeline
) -> None:
    # Given a list with two headings, which can't be searched, and the second is hidden
    await ingest(pipeline, sent={LIST: "# Fruit\n# Spam"})
    _, spam = read_records(storage, "heading")
    await hide(storage, spam.id)

    # When an item is added between them, and the first heading is another one
    await ingest(pipeline, sent={LIST: "# Bread\nspam\n# Spam"})

    # Then the second heading is still hidden, and the new one isn't
    hidden = {
        heading.metadata["text"]: read_weight(storage, heading.id).tombstoned
        for heading in read_records(storage, "heading")
    }
    assert hidden == {"# Bread": False, "# Spam": True}

    # When that heading gives way to another one
    await ingest(pipeline, sent={LIST: "# Bread\nspam\n# Ham"})

    # Then nothing is hidden any more
    assert not any(
        read_weight(storage, record.id).tombstoned
        for name in ("heading", "item")
        for record in read_records(storage, name)
    )


async def too_late(_texts: Sequence[str]) -> list[list[float]]:
    raise AssertionError("embedding is slow, so what is wrong has to be found before")


@pytest.mark.usefixtures("lists")
@pytest.mark.parametrize(
    ("plugin_type", "text", "reason"),
    [
        pytest.param(
            ListPlugin,
            "untitled",
            "Record 'list' failed validation: 'title' is a required property",
            id="a document that doesn't fit its type",
        ),
        pytest.param(
            ForgetfulPlugin,
            "pears",
            "Plugin 'lists' doesn't declare the record type 'item'",
            id="a type that isn't declared",
        ),
    ],
)
async def test_a_source_that_does_not_fit_leaves_the_old_version(
    storage: StorageAdapter,
    pipeline: IngestionPipeline,
    plugin_type: type[ListPlugin],
    text: str,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a stored list with a rated item
    await ingest(pipeline, sent={LIST: "apples"})
    [apples] = read_records(storage, "item")
    await rate(storage, apples.id, 3)

    # When a new version can't be stored as the plugin parsed it
    monkeypatch.setattr("team_mind_mcp.source_records.embed_in_background", too_late)
    bundle = IngestionBundle(uris=[LIST], contents={LIST: text}, storage=storage)
    stored = await plugin_type().store(bundle)

    # Then the failure says why, and the old version is as it was
    assert bundle.failures == {LIST: f"it could not be stored: {reason}"}
    assert stored.events() == []
    assert read_records(storage, "item") == [apples]
    assert read_weight(storage, apples.id).usage_score == 3


async def test_a_source_that_cannot_be_read_does_not_stop_the_others(
    storage: StorageAdapter,
) -> None:
    # Given a source that is out of reach, and a text that was sent in
    bundle = IngestionBundle(
        uris=[LIST, OTHER], contents={OTHER: "saw"}, storage=storage
    )

    # When both are stored
    stored = await ListPlugin().store(bundle)

    # Then the failure is named, and the text is stored
    assert bundle.failures == {
        LIST: f"it could not be read: {LIST} is out of reach",
    }
    assert stored.uris == [OTHER]


async def test_a_source_that_is_stored_by_others_during_the_reading_is_read_again(
    storage: StorageAdapter,
) -> None:
    # Given another program that stores a newer list while this one reads an older one
    texts = iter(["apples", "apples\npears\nplums"])

    async def read_slowly(uri: str) -> str:
        text = next(texts)
        if text == "apples":
            newer = {uri: "apples\npears"}
            other = IngestionBundle(uris=[uri], contents=newer, storage=storage)
            await ListPlugin().store(other)
        return text

    # When this one stores it
    bundle = IngestionBundle(uris=[LIST], storage=storage)
    await ListPlugin(read_slowly).store(bundle)

    # Then it doesn't put the older list back, but what is there by now
    items = [item.metadata["text"] for item in read_records(storage, "item")]
    assert items == ["apples", "pears", "plums"]


async def test_a_bundle_without_storage_is_refused() -> None:
    # Given a bundle that no pipeline made
    bundle = IngestionBundle(uris=[LIST])

    # When its sources are stored, then the error says what is missing
    with pytest.raises(RuntimeError, match="storage must be set"):
        await ListPlugin().store(bundle)
