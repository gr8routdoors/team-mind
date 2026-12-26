"""Shared fixtures: every test runs away from the developer's real data."""

import os
from pathlib import Path

import pytest

REAL_HOME = Path.home()


@pytest.fixture(autouse=True)
def isolated_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Give each test an empty home folder, so ``~/.team-mind`` is never real.

    Subprocesses inherit the environment, so this covers tests that run the
    command line as well as tests that call the code directly.
    """
    home = tmp_path_factory.mktemp("home")
    # uv keeps its downloads under the home folder; keep using the real cache.
    if "UV_CACHE_DIR" not in os.environ:
        cache_root = os.environ.get("XDG_CACHE_HOME") or REAL_HOME / ".cache"
        monkeypatch.setenv("UV_CACHE_DIR", str(Path(cache_root) / "uv"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("TEAM_MIND_DB_PATH", raising=False)
    return home
