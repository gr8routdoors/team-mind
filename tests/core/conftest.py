"""Shared fixtures for the tests that call the code directly.

``storage``, ``records``, ``registry`` and ``pipeline`` belong together, as they do in
the server: a plugin added to the registry gets what the pipeline ingests, and what it
stores is in the storage.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from files import write_file

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage


@pytest.fixture
async def storage(
    tmp_path_factory: pytest.TempPathFactory,
) -> AsyncIterator[SqliteStorage]:
    """The storage of every tenant. There is only the default one at first."""
    storage = SqliteStorage(str(tmp_path_factory.mktemp("team-mind")))
    await storage.open()
    yield storage
    await storage.close()


@pytest.fixture
async def records(storage: SqliteStorage) -> SqliteRecordStore:
    """The records of the default tenant, of which there are none yet."""
    return await storage.records_of("default")


@pytest.fixture
def registry() -> PluginRegistry:
    """A registry without plugins."""
    return PluginRegistry()


@pytest.fixture
def pipeline(registry: PluginRegistry, storage: SqliteStorage) -> IngestionPipeline:
    """The pipeline that serves the plugins in ``registry``."""
    return IngestionPipeline(registry, storage=storage)


@pytest.fixture
def markdown(registry: PluginRegistry, storage: SqliteStorage) -> MarkdownPlugin:
    """The Markdown plugin, registered to receive every semantic type."""
    plugin = MarkdownPlugin(storage)
    registry.register(plugin, semantic_types=["*"])
    return plugin


@pytest.fixture
def page(tmp_path: Path) -> Path:
    """A Markdown file to ingest. Write another text with ``write_file``."""
    file = tmp_path / "page.md"
    write_file(file, "Some text.")
    return file
