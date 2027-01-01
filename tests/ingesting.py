"""Ingesting for a test, also while another program uses the same database."""

import sqlite3
from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.plugins import IngestionBundle
from team_mind_mcp.storage import StorageAdapter


async def ingest(
    pipeline: IngestionPipeline,
    *uris: str,
    sent: Mapping[str, str | None] | None = None,
) -> IngestionBundle:
    """Ingest sources by their URI, and then the texts that are sent in.

    Args:
        pipeline: Where to.
        uris: The sources to read.
        sent: A text for each URI, or None to read its source after all. That is for
            tests that try both.
    """
    sent = sent or {}
    texts = {uri: text for uri, text in sent.items() if text is not None}
    bundle = await pipeline.ingest(
        [*uris, *sent],
        contents=texts,
        declared_media_types=dict.fromkeys(texts, "text/markdown"),
    )
    assert bundle is not None
    return bundle


@contextmanager
def another_program_writing(storage: StorageAdapter) -> Generator[None]:
    """Keep everyone else from writing to the database for a while."""
    with closing(sqlite3.connect(storage.db_path)) as program:
        program.execute("BEGIN IMMEDIATE")
        yield
