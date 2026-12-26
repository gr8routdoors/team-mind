"""Tests for what an ingestion says became of each item."""

from dataclasses import replace

import pytest

from team_mind_mcp.ingestion import IngestionBundle, IngestionEvent, IngestionPipeline
from team_mind_mcp.ingestion_report import describe_ingestion
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.server import IngestObserver, IngestProcessor, PluginRegistry
from team_mind_mcp.storage import StorageAdapter


class Processor(IngestProcessor):
    """Stores nothing, and answers as it is told to."""

    def __init__(self, name, stores=(), cannot_read=(), error=None):
        self._name = name
        self._stores = stores
        self._cannot_read = cannot_read
        self._error = error

    @property
    def name(self):
        return self._name

    async def process_bundle(self, bundle):
        if self._error:
            raise self._error
        for uri in self._cannot_read:
            bundle.failures[uri] = "it is locked"
        return [
            IngestionEvent(plugin=self.name, record_type="note", uris=[uri])
            for uri in self._stores
        ]


class Observer(IngestObserver):
    def __init__(self):
        self.seen = []

    @property
    def name(self):
        return "observer"

    async def on_ingest_complete(self, events):
        self.seen += [uri for event in events for uri in event.uris]


async def ingest(uris, *plugins):
    registry = PluginRegistry()
    for plugin in plugins:
        registry.register(plugin, semantic_types=["*"])
    return await IngestionPipeline(registry).ingest(
        uris,
        contents={uri: "text" for uri in uris},
        declared_media_types={uri: "text/plain" for uri in uris},
    )


@pytest.mark.asyncio
async def test_each_item_gets_one_outcome():
    # Given a processor that stores one item, cannot read one, and has nothing
    # to do for one
    processor = Processor("notes", stores=["n:1"], cannot_read=["n:2"])

    # When the three are ingested
    bundle = await ingest(["n:1", "n:2", "n:3"], processor)

    # Then each has its own outcome
    assert bundle.stored_uris == ["n:1"]
    assert bundle.failures == {"n:2": "it is locked"}
    assert bundle.unchanged_uris == ["n:3"]
    assert describe_ingestion(bundle) == (
        "Stored 1 item. 1 item had nothing new to store. "
        "Not stored: n:2 (it is locked)."
    )


@pytest.mark.asyncio
async def test_an_item_that_one_processor_stored_is_stored():
    # Given two processors, of which only the second can read the item
    first = Processor("first", cannot_read=["n:1"])
    second = Processor("second", stores=["n:1"])

    # When it is ingested
    bundle = await ingest(["n:1"], first, second)

    # Then it counts as stored
    assert bundle.stored_uris == ["n:1"]
    assert bundle.failures == {}


@pytest.mark.asyncio
async def test_a_processor_that_skips_an_item_hides_no_failure():
    # Given a processor that cannot read the item, and one that has no use for it
    first = Processor("first", cannot_read=["n:1"])
    second = Processor("second")

    # When it is ingested
    bundle = await ingest(["n:1"], first, second)

    # Then the caller still hears that it could not be read
    assert bundle.failures == {"n:1": "it is locked"}
    assert bundle.unchanged_uris == []


@pytest.mark.asyncio
async def test_a_processor_that_skips_an_item_hides_no_crash():
    # Given a processor that raises, and one that has no use for the item
    broken = Processor("broken", error=RuntimeError("out of paper"))

    # When it is ingested
    bundle = await ingest(["n:1"], broken, Processor("second"))

    # Then the caller hears that it may be lost
    assert bundle.uncertain_uris == ["n:1"]
    assert bundle.unchanged_uris == []


@pytest.mark.asyncio
async def test_an_observer_that_is_not_async_harms_nothing():
    # Given an observer written as an ordinary method, which raises
    class Broken(Observer):
        name = "broken"

        def on_ingest_complete(self, events):
            raise RuntimeError("broken")

    broken, observer = Broken(), Observer()

    # When an item is ingested
    bundle = await ingest(["n:1"], Processor("p", stores=["n:1"]), broken, observer)

    # Then it counts as stored, and the other observer hears of it
    assert bundle.stored_uris == ["n:1"]
    assert observer.seen == ["n:1"]


@pytest.mark.asyncio
async def test_a_failing_processor_does_not_silence_the_others():
    # Given a processor that raises, one that stores the item, and an observer
    broken = Processor("broken", error=RuntimeError("out of paper"))
    working = Processor("working", stores=["n:1"])
    observer = Observer()

    # When the item is ingested
    bundle = await ingest(["n:1"], broken, working, observer)

    # Then the store counts, the observer hears of it, and the failure is named
    assert bundle.stored_uris == ["n:1"]
    assert observer.seen == ["n:1"]
    assert bundle.plugin_errors == {"broken": "RuntimeError: out of paper"}
    assert "'broken' failed" in describe_ingestion(bundle)


@pytest.mark.asyncio
async def test_a_failing_processor_is_not_reported_as_nothing_stored():
    # Given only a processor that raises, which may have stored part by then
    broken = Processor("broken", error=RuntimeError("out of paper"))

    # When an item is ingested
    report = describe_ingestion(await ingest(["n:1"], broken))

    # Then the report claims neither a store nor that there was none
    assert "Stored" not in report
    assert "Nothing was stored" not in report
    assert "'broken' failed" in report
    assert "Perhaps not stored: n:1." in report


@pytest.mark.asyncio
async def test_unchanged_and_unreadable_files_are_told_apart(tmp_path, tenants):
    # Given a stored file, and one that is not text
    storage = StorageAdapter(str(tmp_path / "data.sqlite"))
    storage.initialize()
    registry = PluginRegistry()
    registry.register(MarkdownPlugin(tenants), semantic_types=["*"])
    pipeline = IngestionPipeline(registry, storage)
    good, binary = tmp_path / "good.md", tmp_path / "binary.md"
    good.write_text("Alpha")
    binary.write_bytes(b"\xff\xfe\x00")
    await pipeline.ingest([good.as_uri()])

    # When both are ingested
    bundle = await pipeline.ingest([good.as_uri(), binary.as_uri()])

    # Then one had nothing new, and the other could not be read
    assert bundle.unchanged_uris == [good.as_uri()]
    assert list(bundle.failures) == [binary.as_uri()]


def test_a_long_list_of_files_is_cut_short():
    # Given more files that nobody can use than anyone wants to read, and a text
    # that was sent in, for a call and for a plugin that failed
    files = [f"file:///{number}.py" for number in range(12)]
    unused = IngestionBundle(
        uris=[*files, "n:1"],
        contents={"n:1": "text"},
        unaccepted=dict.fromkeys([*files, "n:1"], "text/x-python"),
        semantic_types=["docs"],
    )
    uncertain = replace(unused, unaccepted={}, uncertain_uris=unused.uris)

    for bundle in (unused, uncertain):
        # When they are described
        report = describe_ingestion(bundle)

        # Then the text and the first files are named, and the rest are counted
        assert "n:1" in report
        assert "file:///9.py" in report
        assert "file:///10.py" not in report
        assert "; and 2 more." in report


def test_every_rejected_or_failed_item_is_named():
    # Given many items that were rejected, or that could not be read
    items = {f"n:{number}": "no" for number in range(12)}
    failed = IngestionBundle(uris=[], failures=items)

    for report in (describe_ingestion(None, items), describe_ingestion(failed)):
        # When they are described
        # Then each of them is named
        assert all(f"{uri} (no)" in report for uri in items)
