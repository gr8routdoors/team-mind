"""
SPEC-008 / STORY-006: EventFilter Semantic Type Support
"""

from pathlib import Path

import pytest
from stand_ins import StandInObserver, StandInProcessor

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.plugins import EventFilter, IngestionEvent
from team_mind_mcp.registry import PluginRegistry


def _event(plugin: str, *semantic_types: str) -> IngestionEvent:
    return IngestionEvent(
        plugin=plugin, record_type="doc", semantic_types=[*semantic_types]
    )


MARKDOWN_DESIGN = _event("markdown_plugin", "architecture_docs")
MARKDOWN_MEETING = _event("markdown_plugin", "meeting_notes")
OTHER_DESIGN = _event("other_plugin", "architecture_docs", "drafts")
OTHER_UNTYPED = _event("other_plugin")
EVENTS = [MARKDOWN_DESIGN, MARKDOWN_MEETING, OTHER_DESIGN, OTHER_UNTYPED]


@pytest.mark.parametrize(
    ("event_filter", "calls"),
    [
        pytest.param(
            EventFilter(semantic_types=["architecture_docs", "recipes"]),
            [[MARKDOWN_DESIGN, OTHER_DESIGN]],
            id="AC-001 any shared type is enough",
        ),
        pytest.param(
            EventFilter(
                plugins=["markdown_plugin"], semantic_types=["architecture_docs"]
            ),
            [[MARKDOWN_DESIGN]],
            id="AC-002 combined with a plugin",
        ),
        pytest.param(
            EventFilter(semantic_types=None), [EVENTS], id="AC-003 None matches all"
        ),
        pytest.param(
            EventFilter(semantic_types=[]), [], id="AC-004 an empty list matches none"
        ),
    ],
)
async def test_an_observer_hears_of_the_semantic_types_it_filters_for(
    registry: PluginRegistry,
    pipeline: IngestionPipeline,
    page: Path,
    event_filter: EventFilter,
    calls: list[list[IngestionEvent]],
) -> None:
    # Given an observer with a filter
    observer = StandInObserver(event_filter=event_filter)
    registry.register(observer)

    # When events with various semantic types are broadcast
    registry.register(StandInProcessor(events=EVENTS), semantic_types=["*"])
    await pipeline.ingest([page.as_uri()])

    # Then it hears those that match, and is not called if none does
    assert observer.calls == calls
