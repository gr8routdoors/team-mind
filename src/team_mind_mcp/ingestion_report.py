"""Says in words what an ingestion did with each of its items."""

from team_mind_mcp.ingestion import IngestionBundle

_MOST_NAMED = 10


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
    types = " without a semantic type"
    if bundle.semantic_types:
        types = f" of type {', '.join(bundle.semantic_types)}"
    not_stored = (
        (rejected or {})
        | bundle.failures
        | {
            uri: f"no plugin is enabled for {media_type}{types}"
            for uri, media_type in bundle.unaccepted.items()
        }
    )

    parts = []
    if bundle.stored_uris:
        parts.append(f"Stored {_count(bundle.stored_uris)}.")
    elif not bundle.plugin_errors:
        parts.append("Nothing was stored.")
    if bundle.unchanged_uris:
        parts.append(f"{_count(bundle.unchanged_uris)} had nothing new to store.")
    if not_stored:
        parts.append(
            f"Not stored: {_name([f'{uri} ({why})' for uri, why in not_stored.items()])}."
        )
    for plugin, error in bundle.plugin_errors.items():
        parts.append(
            f"The plugin '{plugin}' failed and may have stored only part: {error}."
        )
    if bundle.uncertain_uris:
        parts.append(f"Perhaps not stored: {_name(bundle.uncertain_uris)}.")
    return " ".join(parts)


def _name(items: list[str]) -> str:
    """Name the first items, and count the rest."""
    named = items[:_MOST_NAMED]
    if len(items) > _MOST_NAMED:
        named.append(f"and {len(items) - _MOST_NAMED} more")
    return "; ".join(named)


def _count(uris: list[str]) -> str:
    return "1 item" if len(uris) == 1 else f"{len(uris)} items"
