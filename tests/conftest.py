"""Shared fixtures: every test runs away from the developer's real data."""

import os
from pathlib import Path

import pytest

from small_model import make_small_model

REAL_HOME = Path.home()


@pytest.fixture(scope="session")
def small_model(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder with a small search model that only knows equal texts."""
    folder = tmp_path_factory.mktemp("model")
    make_small_model(folder)
    return folder


@pytest.fixture(autouse=True)
def isolated_home(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    small_model: Path,
) -> Path:
    """Give each test an empty home folder, so ``~/.team-mind`` is never real.

    Subprocesses inherit the environment, so this covers tests that run the
    command line as well as tests that call the code directly.
    """
    home = tmp_path_factory.mktemp("home")
    # uv keeps its downloads under the home folder; keep using the real cache.
    cache_root = Path(os.environ.get("XDG_CACHE_HOME") or REAL_HOME / ".cache")
    if "UV_CACHE_DIR" not in os.environ:
        monkeypatch.setenv("UV_CACHE_DIR", str(cache_root / "uv"))
    # The same goes for the real search model, in the tests that use it.
    if "HF_HOME" not in os.environ:
        monkeypatch.setenv("HF_HOME", str(cache_root / "huggingface"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("TEAM_MIND_DB_PATH", raising=False)
    monkeypatch.setenv("TEAM_MIND_MODEL_DIR", str(small_model))
    return home
