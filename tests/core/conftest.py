"""Shared fixtures for the tests that call the code directly."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from team_mind_mcp.tenant_manager import TenantStorageManager


@pytest.fixture
def tenants(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TenantStorageManager]:
    """The storage of every tenant. There is only the default one at first."""
    base_path: Path = tmp_path_factory.mktemp("team-mind")
    manager = TenantStorageManager(str(base_path))
    manager.initialize()
    yield manager
    manager.close()
