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
    # uv, the search model and Pyright keep downloads under the home folder. Point
    # them at the real ones, so that no test downloads them again.
    cache_root = Path(os.environ.get("XDG_CACHE_HOME") or REAL_HOME / ".cache")
    downloads = {
        "UV_CACHE_DIR": cache_root / "uv",
        "HF_HOME": cache_root / "huggingface",
        "PYRIGHT_PYTHON_CACHE_DIR": cache_root,
    }
    for name, folder in downloads.items():
        if name not in os.environ:
            monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("TEAM_MIND_DB_PATH", raising=False)
    monkeypatch.setenv("TEAM_MIND_MODEL_DIR", str(small_model))
    return home
