"""
SPEC-003 / STORY-004: Two-Phase Ingestion Pipeline
"""

import asyncio
from pathlib import Path

import pytest
from stand_ins import StandInObserver, StandInProcessor

from team_mind_mcp.ingestion import IngestionBundle, IngestionEvent, IngestionPipeline
from team_mind_mcp.server import PluginRegistry


def _events(plugin: str, *record_types: str) -> list[IngestionEvent]:
    return [IngestionEvent(plugin=plugin, record_type=name) for name in record_types]


class SlowProcessor(StandInProcessor):
    """Takes its time before it reports anything."""

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        await asyncio.sleep(0.1)
        return await super().process_bundle(bundle)


@pytest.mark.asyncio
async def test_the_events_of_all_processors_are_returned_in_one_list(
    registry: PluginRegistry, pipeline: IngestionPipeline, page: Path
) -> None:
    """
    AC-001: Phase 1 Collects Events
    AC-005: Pipeline Returns Events
    AC-006: Multiple Processors Emit Events
    """
    # Given a processor that reports two events, and one that reports three
    two = _events("first", "a", "b")
    three = _events("second", "c", "d", "e")
    registry.register(StandInProcessor("first", events=two), semantic_types=["*"])
    registry.register(StandInProcessor("second", events=three), semantic_types=["*"])

    # When the pipeline ingests a bundle
    bundle = await pipeline.ingest([page.as_uri()])

    # Then the returned bundle has all five in a single flat list
    assert bundle is not None
    assert bundle.events == [*two, *three]


@pytest.mark.asyncio
async def test_observers_are_called_once_all_processors_have_finished(
    registry: PluginRegistry, pipeline: IngestionPipeline, page: Path
) -> None:
    """
    AC-002: Phase 2 Broadcasts to Observers
    AC-003: Observers Run After Processors Complete
    """
    # Given a slow processor, a quick one, and an observer
    late, early = _events("slow", "a"), _events("quick", "b")
    registry.register(SlowProcessor("slow", events=late), semantic_types=["*"])
    registry.register(StandInProcessor("quick", events=early), semantic_types=["*"])
    observer = StandInObserver()
    registry.register(observer)

    # When the pipeline ingests a bundle
    await pipeline.ingest([page.as_uri()])

    # Then the observer is called once, and hears of the slow one's work too
    assert observer.calls == [[*late, *early]]


@pytest.mark.asyncio
async def test_an_observer_without_a_filter_is_called_when_there_are_no_events(
    registry: PluginRegistry, pipeline: IngestionPipeline, page: Path
) -> None:
    """
    AC-004: Without Events, Only Unfiltered Observers Are Called
    """
    # Given a processor that reports no events
    registry.register(StandInProcessor(events=[]), semantic_types=["*"])
    observer = StandInObserver()
    registry.register(observer)

    # When the pipeline ingests a bundle
    await pipeline.ingest([page.as_uri()])

    # Then the observer is still called, with an empty list
    assert observer.calls == [[]]
