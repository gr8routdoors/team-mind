"""
SPEC-006 / STORY-001: EventFilter Data Model
SPEC-006 / STORY-002: Filtered Observer Broadcast
"""

from pathlib import Path

import pytest
from stand_ins import StandInObserver, StandInProcessor

from team_mind_mcp.ingestion import IngestionEvent, IngestionPipeline
from team_mind_mcp.server import EventFilter, IngestObserver, PluginRegistry

JAVA_CODE = IngestionEvent(
    plugin="java_plugin", record_type="code_signature", uris=["u1"], doc_ids=[1]
)
JAVA_TEST = IngestionEvent(
    plugin="java_plugin", record_type="test_case", uris=["u2"], doc_ids=[2]
)
MARKDOWN_CHUNK = IngestionEvent(
    plugin="markdown_plugin", record_type="markdown_chunk", uris=["u3"], doc_ids=[3]
)
TRAVEL_INTEREST = IngestionEvent(
    plugin="travel_plugin", record_type="user_interest", uris=["u4"], doc_ids=[4]
)
PYTHON_CODE = IngestionEvent(
    plugin="python_plugin", record_type="code_signature", uris=["u5"], doc_ids=[5]
)
EVENTS = [JAVA_CODE, JAVA_TEST, MARKDOWN_CHUNK, TRAVEL_INTEREST, PYTHON_CODE]


class PlainObserver(IngestObserver):
    """Declares nothing but its name."""

    @property
    def name(self) -> str:
        return "plain_observer"


@pytest.fixture(autouse=True)
def reporter(registry: PluginRegistry) -> None:
    """A processor that reports ``EVENTS`` for each ingestion."""
    registry.register(StandInProcessor(events=EVENTS), semantic_types=["*"])


def test_an_observer_has_no_filter_unless_it_declares_one() -> None:
    """STORY-001 AC-002: Default event_filter Is None"""
    assert PlainObserver().event_filter is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_filter", "heard"),
    [
        pytest.param(None, EVENTS, id="STORY-002 AC-001 no filter"),
        pytest.param(EventFilter(), EVENTS, id="STORY-001 AC-004 empty filter"),
        pytest.param(
            EventFilter(plugins=["java_plugin"]),
            [JAVA_CODE, JAVA_TEST],
            id="STORY-002 AC-002 and AC-003 by plugin",
        ),
        pytest.param(
            EventFilter(record_types=["code_signature"]),
            [JAVA_CODE, PYTHON_CODE],
            id="STORY-002 AC-004 by record type",
        ),
        pytest.param(
            EventFilter(plugins=["java_plugin"], record_types=["code_signature"]),
            [JAVA_CODE],
            id="STORY-002 AC-005 by both",
        ),
    ],
)
async def test_an_observer_hears_what_its_filter_lets_through(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    page: Path,
    event_filter: EventFilter | None,
    heard: list[IngestionEvent],
) -> None:
    """STORY-001 AC-001 and AC-003: the filter that an observer declares counts"""
    # Given an observer that declares a filter
    observer = StandInObserver(event_filter=event_filter)
    registry.register(observer)

    # When five events of four plugins are broadcast
    await pipeline.ingest([page.as_uri()])

    # Then it hears those that match every field of the filter
    assert observer.calls == [heard]


@pytest.mark.asyncio
async def test_an_observer_is_not_called_when_nothing_matches(
    registry: PluginRegistry, pipeline: IngestionPipeline, page: Path
) -> None:
    """STORY-002 AC-006: No Matching Events Skips Observer"""
    # Given an observer that filters for a plugin that isn't there
    observer = StandInObserver(event_filter=EventFilter(plugins=["nonexistent"]))
    registry.register(observer)

    # When events from other plugins are broadcast
    await pipeline.ingest([page.as_uri()])

    # Then it is not called at all
    assert observer.calls == []


@pytest.mark.asyncio
async def test_one_observers_filter_does_not_affect_another(
    registry: PluginRegistry, pipeline: IngestionPipeline, page: Path
) -> None:
    """STORY-002 AC-007: Mixed Filtered and Unfiltered Observers"""
    # Given one observer with a filter, and one without
    hears_all = StandInObserver("hears_all")
    hears_travel = StandInObserver(
        "hears_travel", event_filter=EventFilter(plugins=["travel_plugin"])
    )
    registry.register(hears_all)
    registry.register(hears_travel)

    # When events of several plugins are broadcast
    await pipeline.ingest([page.as_uri()])

    # Then only the first hears everything
    assert hears_all.calls == [EVENTS]
    assert hears_travel.calls == [[TRAVEL_INTEREST]]
