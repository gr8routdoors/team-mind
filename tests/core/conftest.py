"""Shared fixtures for the tests that call the code directly.

``tenants``, ``storage``, ``registry`` and ``pipeline`` belong together, as they do in
the server: a plugin added to the registry gets what the pipeline ingests, and what it
stores is in the storage.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from files import write_file

from team_mind_mcp.ingestion import IngestionPipeline
from team_mind_mcp.markdown import MarkdownPlugin
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.storage import StorageAdapter
from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
def tenants(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TenantStorageManager]:
    """The storage of every tenant. There is only the default one at first."""
    manager = TenantStorageManager(str(tmp_path_factory.mktemp("team-mind")))
    manager.initialize()
    yield manager
    manager.close()


@pytest.fixture
def storage(tenants: TenantStorageManager) -> StorageAdapter:
    """The storage of the default tenant, with nothing in it."""
    return tenants.get_adapter("default")


@pytest.fixture
def registry() -> PluginRegistry:
    """A registry without plugins."""
    return PluginRegistry()


@pytest.fixture
def pipeline(
    registry: PluginRegistry, tenants: TenantStorageManager
) -> IngestionPipeline:
    """The pipeline that serves the plugins in ``registry``."""
    return IngestionPipeline(registry, tenant_manager=tenants)


@pytest.fixture
def markdown(registry: PluginRegistry, tenants: TenantStorageManager) -> MarkdownPlugin:
    """The Markdown plugin, registered to receive every semantic type."""
    plugin = MarkdownPlugin(tenants)
    registry.register(plugin, semantic_types=["*"])
    return plugin


@pytest.fixture
def page(tmp_path: Path) -> Path:
    """A Markdown file to ingest. Write another text with ``write_file``."""
    file = tmp_path / "page.md"
    write_file(file, "Some text.")
    return file
