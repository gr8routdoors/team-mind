"""What an ingestion says became of each item."""

from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

import pytest
from files import write_file
from stand_ins import StandInObserver, StandInProcessor

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.ingestion_report import IngestionOutcome, describe_ingestion
from team_mind_mcp.plugins import IngestionBundle, IngestionEvent
from team_mind_mcp.storage import StorageError


class UnevenProcessor(StandInProcessor):
    """Stores some items, can't read others, and has no use for the rest."""

    def __init__(
        self, name: str, *, stores: Sequence[str] = (), cannot_read: Sequence[str] = ()
    ) -> None:
        stored = [IngestionEvent(name, "note", uris=[uri]) for uri in stores]
        super().__init__(name, events=stored)
        self._cannot_read = cannot_read

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        bundle.failures.update(dict.fromkeys(self._cannot_read, "it is locked"))
        return await super().process_bundle(bundle)


class BrokenProcessor(StandInProcessor):
    """Raises, perhaps after it has stored something."""

    def __init__(self, name: str, error: Exception | None = None) -> None:
        super().__init__(name)
        self._error = error or RuntimeError("out of paper")

    async def process_bundle(self, bundle: IngestionBundle) -> NoReturn:
        del bundle
        raise self._error


class BrokenObserver(StandInObserver):
    """Raises as soon as it is called, because its method isn't async."""

    def on_ingest_complete(self, events: list[IngestionEvent]) -> NoReturn:
        del events
        raise RuntimeError("out of paper")


async def ingest(
    pipeline: IngestionPipeline,
    uris: list[str],
    *plugins: StandInProcessor | StandInObserver,
) -> IngestionOutcome:
    """Ingest a text under each URI, with these plugins."""
    for plugin in plugins:
        pipeline.registry.register(plugin, semantic_types=["*"])
    return await pipeline.ingest(
        uris,
        contents=dict.fromkeys(uris, "text"),
        declared_media_types=dict.fromkeys(uris, "text/plain"),
    )


async def test_each_item_gets_one_outcome(pipeline: IngestionPipeline) -> None:
    # Given a processor that stores one item, and cannot read another
    processor = UnevenProcessor("notes", stores=["n:1"], cannot_read=["n:2"])

    # When both are ingested, and one that it has no use for
    outcome = await ingest(pipeline, ["n:1", "n:2", "n:3"], processor)

    # Then each has its own outcome
    assert outcome.stored_uris == ["n:1"]
    assert outcome.failures == {"n:2": "it is locked"}
    assert outcome.unchanged_uris == ["n:3"]
    assert describe_ingestion(outcome) == (
        "Stored 1 item. 1 item had nothing new to store. "
        "Not stored: n:2 (it is locked)."
    )


async def test_an_item_that_one_processor_stored_is_stored(
    pipeline: IngestionPipeline,
) -> None:
    # Given two processors, of which only the second can read the item
    first = UnevenProcessor("first", cannot_read=["n:1"])
    second = UnevenProcessor("second", stores=["n:1"])

    # When it is ingested, then it counts as stored
    outcome = await ingest(pipeline, ["n:1"], first, second)
    assert outcome.stored_uris == ["n:1"]
    assert outcome.failures == {}


async def test_a_processor_that_skips_an_item_hides_no_failure(
    pipeline: IngestionPipeline,
) -> None:
    # Given a processor that cannot read the item, and one that has no use for it
    first = UnevenProcessor("first", cannot_read=["n:1"])
    second = UnevenProcessor("second")

    # When it is ingested, then the caller still hears that it could not be read
    outcome = await ingest(pipeline, ["n:1"], first, second)
    assert outcome.failures == {"n:1": "it is locked"}
    assert outcome.unchanged_uris == []


async def test_a_text_that_was_sent_in_is_named_after_any_number_of_files(
    pipeline: IngestionPipeline, tmp_path: Path
) -> None:
    # Given more files than are named, and a text that was sent in
    files = [write_file(tmp_path / f"{number:02}.md", "Text.") for number in range(12)]

    # When they are ingested, and no processor takes them
    outcome = await pipeline.ingest(
        [tmp_path.as_uri(), "n:1"],
        contents={"n:1": "text"},
        declared_media_types={"n:1": "text/plain"},
    )

    # Then the text is named, and not just counted with the last files
    assert outcome.unaccepted.keys() == {*files, "n:1"}
    assert "n:1" in describe_ingestion(outcome)


@pytest.mark.parametrize(
    "others",
    [
        pytest.param([], id="alone"),
        pytest.param([UnevenProcessor("idle")], id="next to one that skips the item"),
    ],
)
async def test_what_a_failing_processor_did_is_reported_as_uncertain(
    pipeline: IngestionPipeline, others: list[StandInProcessor]
) -> None:
    # Given a processor that raises, and may have stored part by then
    broken = BrokenProcessor("broken")

    # When an item is ingested, then it counts neither as stored nor as skipped
    outcome = await ingest(pipeline, ["n:1"], broken, *others)
    assert outcome.stored_uris == outcome.unchanged_uris == []
    assert outcome.uncertain_uris == ["n:1"]

    # And the report claims neither a store nor that there was none
    assert describe_ingestion(outcome) == (
        "The plugin 'broken' failed and may have stored only part: "
        "RuntimeError: out of paper. Perhaps not stored: n:1."
    )


async def test_a_failing_processor_does_not_silence_the_others(
    pipeline: IngestionPipeline,
) -> None:
    # Given a processor that raises, one that stores the item, and an observer
    working = UnevenProcessor("working", stores=["n:1"])
    observer = StandInObserver()

    # When the item is ingested
    outcome = await ingest(
        pipeline, ["n:1"], BrokenProcessor("broken"), working, observer
    )

    # Then it counts as stored, and the observer hears of it
    assert outcome.stored_uris == ["n:1"]
    assert outcome.uncertain_uris == []
    assert observer.calls == [outcome.events]
    assert [event.plugin for event in outcome.events] == ["working"]

    # And the failure is named
    assert outcome.plugin_errors == {"broken": "RuntimeError: out of paper"}
    assert describe_ingestion(outcome) == (
        "Stored 1 item. The plugin 'broken' failed and may have stored only part: "
        "RuntimeError: out of paper."
    )


async def test_a_failing_database_is_named_in_its_own_words(
    pipeline: IngestionPipeline,
) -> None:
    # Given a processor that the database stops, which has its own kind of error
    error = StorageError("database is locked")
    error.__cause__ = TimeoutError()

    # When an item is ingested, then that is the kind that is named
    outcome = await ingest(pipeline, ["n:1"], BrokenProcessor("broken", error))
    assert outcome.plugin_errors == {"broken": "TimeoutError: database is locked"}


async def test_a_failing_observer_does_not_silence_the_others(
    pipeline: IngestionPipeline, caplog: pytest.LogCaptureFixture
) -> None:
    # Given an observer that raises, and one that listens
    processor = UnevenProcessor("notes", stores=["n:1"])
    observer = StandInObserver()

    # When an item is ingested
    outcome = await ingest(
        pipeline, ["n:1"], processor, BrokenObserver("broken"), observer
    )

    # Then it counts as stored, the second one hears of it, and the log names the first
    assert outcome.stored_uris == ["n:1"]
    assert observer.calls == [outcome.events]
    assert caplog.messages == ["Observer 'broken' failed on completed ingestion"]


@pytest.mark.usefixtures("markdown")
async def test_unchanged_and_unreadable_files_are_told_apart(
    pipeline: IngestionPipeline, page: Path, tmp_path: Path
) -> None:
    # Given a page that is stored, one that is new, and a file that isn't text
    stored, new = page.as_uri(), write_file(tmp_path / "new.md", "New.")
    binary = tmp_path / "binary.md"
    binary.write_bytes(b"\xff\xfe\x00")
    await pipeline.ingest([stored])

    # When all of them are ingested
    outcome = await pipeline.ingest([stored, new, binary.as_uri()])

    # Then each has its own outcome
    assert outcome.unchanged_uris == [stored]
    assert outcome.stored_uris == [new]
    assert list(outcome.failures) == [binary.as_uri()]


FILES = [f"file:///{number}.py" for number in range(12)]
ITEMS = [*FILES, "n:1"]


@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param(
            IngestionOutcome(sent_uris={"n:1"}, unaccepted=dict.fromkeys(ITEMS, "a/b")),
            id="nobody takes them",
        ),
        pytest.param(
            IngestionOutcome(sent_uris={"n:1"}, uncertain_uris=ITEMS),
            id="a plugin failed on them",
        ),
    ],
)
def test_a_long_list_of_files_is_cut_short(outcome: IngestionOutcome) -> None:
    # Given more files than anyone wants to read about, and a text that was sent in
    # When what became of them is described
    report = describe_ingestion(outcome)

    # Then the text and the first ten files are named, and the rest are counted
    assert [uri for uri in ITEMS if uri in report] == [*FILES[:10], "n:1"]
    assert "; and 2 more." in report


def test_every_rejected_or_failed_item_is_named() -> None:
    # Given many items that were rejected, or that could not be read
    items = {f"n:{number}": "no" for number in range(12)}

    # When they are described, then each of them is named
    named = "; ".join(f"{uri} (no)" for uri in items)
    rejected = describe_ingestion(IngestionOutcome(), items)
    failed = describe_ingestion(IngestionOutcome(failures=items))
    for report in (rejected, failed):
        assert report == f"Nothing was stored. Not stored: {named}."
