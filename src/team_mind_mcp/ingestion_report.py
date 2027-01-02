"""What an ingestion did with each of its items, and how to say it in words."""

from collections.abc import Iterable, Set
from dataclasses import dataclass, field

from team_mind_mcp.plugins import IngestionEvent

# A folder can hold many files that no plugin takes, so only the first are named.
_MOST_FILES_NAMED = 10


@dataclass(kw_only=True)
class IngestionOutcome:
    """What became of the items of an ingestion.

    Attributes:
        semantic_types: What the sender said that they mean.
        sent_uris: Those whose text was sent in.
        failures: Those that could not be read or stored, each with the reason.
        unaccepted: Those that no enabled processor accepts, each with its media type.
        stored_uris: Those that at least one processor stored something for.
        unchanged_uris: Those that were read and gave a processor nothing new to store.
        uncertain_uris: Those that a processor may have stored part of before it
            raised, and that no other processor stored.
        plugin_errors: The processors that raised, each with the error.
        events: What the processors stored.
    """

    semantic_types: list[str] = field(default_factory=list[str])
    sent_uris: Set[str] = frozenset()
    failures: dict[str, str] = field(default_factory=dict[str, str])
    unaccepted: dict[str, str] = field(default_factory=dict[str, str])
    stored_uris: list[str] = field(default_factory=list[str])
    unchanged_uris: list[str] = field(default_factory=list[str])
    uncertain_uris: list[str] = field(default_factory=list[str])
    plugin_errors: dict[str, str] = field(default_factory=dict[str, str])
    events: list[IngestionEvent] = field(default_factory=list[IngestionEvent])

    def sort_out(self, uris: Iterable[str], given_to_failed: Set[str]) -> None:
        """Tell which items were stored, which weren't, and which perhaps were.

        One processor storing an item is enough. Otherwise one that could not read it,
        or that raised, matters more than one that had no use for it.

        Args:
            uris: All items that the processors were given, or that nobody accepts.
            given_to_failed: Those that a processor had when it raised.
        """
        stored = {uri for event in self.events for uri in event.uris}
        for uri in uris:
            if uri in stored:
                self.stored_uris.append(uri)
                self.failures.pop(uri, None)
            elif uri in self.failures or uri in self.unaccepted:
                continue
            elif uri in given_to_failed:
                self.uncertain_uris.append(uri)
            else:
                self.unchanged_uris.append(uri)


def describe_ingestion(
    outcome: IngestionOutcome, rejected: dict[str, str] | None = None
) -> str:
    """Describe what became of the items, for whoever sent them in.

    Args:
        outcome: What the pipeline returned.
        rejected: Items that never reached the pipeline, each with the reason.
    """
    rejected = rejected or {}
    # The caller may hold the only other copy of a text that was sent in, and has to
    # act on each failure.
    important = rejected.keys() | outcome.failures.keys() | outcome.sent_uris
    types = " without a semantic type"
    if outcome.semantic_types:
        types = f" of type {', '.join(outcome.semantic_types)}"
    not_stored = (
        rejected
        | outcome.failures
        | {
            uri: f"no plugin is enabled for {media_type}{types}"
            for uri, media_type in outcome.unaccepted.items()
        }
    )

    parts: list[str] = []
    if outcome.stored_uris:
        parts.append(f"Stored {_count(outcome.stored_uris)}.")
    elif not outcome.plugin_errors:
        parts.append("Nothing was stored.")
    if outcome.unchanged_uris:
        parts.append(f"{_count(outcome.unchanged_uris)} had nothing new to store.")
    if not_stored:
        reasons = {uri: f"{uri} ({why})" for uri, why in not_stored.items()}
        parts.append(f"Not stored: {_name(reasons, important)}.")
    for plugin, error in outcome.plugin_errors.items():
        parts.append(
            f"The plugin '{plugin}' failed and may have stored only part: {error}."
        )
    if outcome.uncertain_uris:
        uncertain = {uri: uri for uri in outcome.uncertain_uris}
        parts.append(f"Perhaps not stored: {_name(uncertain, important)}.")
    return " ".join(parts)


def _name(items: dict[str, str], important: set[str]) -> str:
    """Name the important items and the first of the others, and count the rest."""
    named = [text for uri, text in items.items() if uri in important]
    others = [text for uri, text in items.items() if uri not in important]
    named += others[:_MOST_FILES_NAMED]
    if len(others) > _MOST_FILES_NAMED:
        named.append(f"and {len(others) - _MOST_FILES_NAMED} more")
    return "; ".join(named)


def _count(uris: list[str]) -> str:
    return "1 item" if len(uris) == 1 else f"{len(uris)} items"
