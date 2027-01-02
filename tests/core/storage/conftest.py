"""Shared fixtures, which give each test one store after the other."""

from collections.abc import AsyncIterator

import pytest
from stores import STORES, StoreUnderTest

from team_mind_mcp.storage import RecordStore, Storage


@pytest.fixture(params=STORES)
def store(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> StoreUnderTest:
    """One store after the other, without any data."""
    return STORES[request.param](tmp_path_factory.mktemp("team-mind"))


@pytest.fixture
async def storage(store: StoreUnderTest) -> AsyncIterator[Storage]:
    """The storage of every tenant. There is only the default one at first."""
    storage = store.connect()
    await storage.open()
    yield storage
    await storage.close()


@pytest.fixture
async def records(storage: Storage) -> RecordStore:
    """The records of the default tenant, of which there are none yet."""
    return await storage.records_of("default")
