"""Says in words what an ingestion did with each of its items."""

from team_mind_mcp.ingestion import IngestionBundle

# A folder can hold many files that no plugin takes, so only the first are named.
_MOST_FILES_NAMED = 10


def describe_ingestion(
    bundle: IngestionBundle | None, rejected: dict[str, str] | None = None
) -> str:
    """Describe what became of the items, for whoever sent them in.

    Args:
        bundle: What the pipeline returned; ``None`` when it had nothing to do.
        rejected: Items that never reached the pipeline, each with the reason.
    """
    if bundle is None:
        bundle = IngestionBundle(uris=[])
    rejected = rejected or {}
    # The caller may hold the only other copy of a text that was sent in, and has to
    # act on each failure.
    important = rejected.keys() | bundle.failures.keys() | bundle.contents.keys()
    types = " without a semantic type"
    if bundle.semantic_types:
        types = f" of type {', '.join(bundle.semantic_types)}"
    not_stored = (
        rejected
        | bundle.failures
        | {
            uri: f"no plugin is enabled for {media_type}{types}"
            for uri, media_type in bundle.unaccepted.items()
        }
    )

    parts: list[str] = []
    if bundle.stored_uris:
        parts.append(f"Stored {_count(bundle.stored_uris)}.")
    elif not bundle.plugin_errors:
        parts.append("Nothing was stored.")
    if bundle.unchanged_uris:
        parts.append(f"{_count(bundle.unchanged_uris)} had nothing new to store.")
    if not_stored:
        reasons = {uri: f"{uri} ({why})" for uri, why in not_stored.items()}
        parts.append(f"Not stored: {_name(reasons, important)}.")
    for plugin, error in bundle.plugin_errors.items():
        parts.append(
            f"The plugin '{plugin}' failed and may have stored only part: {error}."
        )
    if bundle.uncertain_uris:
        uncertain = {uri: uri for uri in bundle.uncertain_uris}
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
