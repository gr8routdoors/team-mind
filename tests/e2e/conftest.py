"""Drives Team Mind the way a person does: the real command line and server.

Tests here use what a person or an MCP client can see, never Team Mind's own
classes. The one exception is making data look older.
"""

import functools
import os
import threading
from collections.abc import Iterator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from installation import TeamMind

SOURCE = Path(__file__).resolve().parents[2] / "src"
SAMPLE_PLUGINS = Path(__file__).parent / "plugins"


@pytest.fixture
def team_mind(tmp_path: Path, isolated_home: Path) -> TeamMind:
    """A fresh installation: empty home folder, empty data folder."""
    data_dir = tmp_path / "team-mind-data"
    data_dir.mkdir()
    python_path = os.pathsep.join([str(SOURCE), str(SAMPLE_PLUGINS)])
    env = {**os.environ, "HOME": str(isolated_home), "PYTHONPATH": python_path}
    return TeamMind(data_dir=data_dir, env=env)


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    """An empty folder for the documents a test wants to ingest."""
    folder = tmp_path / "notes"
    folder.mkdir()
    return folder


@pytest.fixture
def website(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """A folder served over HTTP on this machine, and its address."""
    folder = tmp_path / "website"
    folder.mkdir()

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args: object, **_options: object) -> None:
            """Leave the test's output alone."""

    handler = functools.partial(QuietHandler, directory=str(folder))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield folder, f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
