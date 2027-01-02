"""Ingesting for a test."""

from collections.abc import Mapping

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.ingestion_report import IngestionOutcome


async def ingest(
    pipeline: IngestionPipeline,
    *uris: str,
    sent: Mapping[str, str | None] | None = None,
) -> IngestionOutcome:
    """Ingest sources by their URI, and then the texts that are sent in.

    Args:
        pipeline: Where to.
        uris: The sources to read.
        sent: A text for each URI, or None to read its source after all. That is for
            tests that try both.
    """
    sent = sent or {}
    texts = {uri: text for uri, text in sent.items() if text is not None}
    return await pipeline.ingest(
        [*uris, *sent],
        contents=texts,
        declared_media_types=dict.fromkeys(texts, "text/markdown"),
    )
