"""Drives Team Mind the way a person does: the real command line and server.

The command line runs as a separate process, and the server is reached over MCP
by the official client. Tests here use what a person or an MCP client can see,
never Team Mind's own classes. The one exception is making data look older.
"""

import functools
import json
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import sqlite_vec
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SOURCE = Path(__file__).resolve().parents[2] / "src"
SAMPLE_PLUGINS = Path(__file__).parent / "plugins"
PATIENCE = timedelta(seconds=60)
CLI = (sys.executable, "-m", "team_mind_mcp.cli")


@dataclass
class Reply:
    """What a tool sent back."""

    text: str
    is_error: bool

    @property
    def data(self) -> Any:
        """The reply parsed as JSON."""
        return json.loads(self.text)


class Client:
    """A connected MCP client, such as an AI assistant would be."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session

    async def tools(self) -> dict[str, dict[str, Any]]:
        """The tools the server offers right now, with the options each takes."""
        listed = await self._session.list_tools()
        return {tool.name: tool.inputSchema["properties"] for tool in listed.tools}

    async def call(self, tool: str, /, **arguments: Any) -> Reply:
        """Call a tool and return its text."""
        result = await self._session.call_tool(tool, arguments)
        text = "\n".join(block.text for block in result.content if block.type == "text")
        return Reply(text=text, is_error=bool(result.isError))

    async def add_plugin(self, name: str, **options: Any) -> None:
        """Add one of the sample plugins and check that it was accepted."""
        reply = await self.call(
            "register_plugin", module_path=f"sample_plugins.{name}", **options
        )
        if reply.is_error:
            raise RuntimeError(f"Could not add {name}: {reply.text}")

    async def ingest(self, *paths: Path, **options: Any) -> Reply:
        """Ingest local files or folders."""
        uris = [path.as_uri() for path in paths]
        return await self.call("ingest_documents", uris=uris, **options)

    async def search(self, query: str, **options: Any) -> list[dict[str, Any]]:
        """Search, best match first. Nothing found is an empty list."""
        reply = await self.call("semantic_search", query=query, **options)
        if reply.is_error:
            raise RuntimeError(f"Search failed: {reply.text}")
        return json.loads(reply.text) if reply.text.startswith("[") else []

    async def by_score(self, **options: Any) -> list[dict[str, Any]]:
        """Retrieve records by score alone, highest first."""
        reply = await self.call("retrieve_documents", query_mode="weight", **options)
        if reply.is_error:
            raise RuntimeError(f"Retrieval failed: {reply.text}")
        return reply.data

    async def rate(self, record: dict[str, Any], signal: int, **options: Any) -> Any:
        """Give feedback on a search result, in the tenant that it came from."""
        reply = await self.call(
            "provide_feedback",
            doc_id=record["id"],
            signal=signal,
            tenant_id=record["tenant_id"],
            **options,
        )
        if reply.is_error:
            raise RuntimeError(f"Feedback failed: {reply.text}")
        return reply.data

    async def feedback_on(self, uri: str, **options: Any) -> list[dict[str, Any]]:
        """List the feedback given on a document, newest first."""
        options = {"tenant_id": "default", **options}
        reply = await self.call("list_feedback", uri=uri, **options)
        if reply.is_error:
            raise RuntimeError(f"Listing feedback failed: {reply.text}")
        return reply.data


@dataclass
class TeamMind:
    """One installation of Team Mind, in its own empty folder."""

    data_dir: Path
    env: dict[str, str]
    db_name: str = "database.sqlite"
    command: tuple[str, ...] = CLI

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run the command line and wait for it to finish."""
        return subprocess.run(
            [*self.command, *self._db_path, *args],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=60,
            check=False,
        )

    @asynccontextmanager
    async def server(self) -> AsyncIterator[Client]:
        """Start the server and connect to it; leaving the block stops it."""
        params = StdioServerParameters(
            command=self.command[0],
            args=[*self.command[1:], *self._db_path, "start"],
            env=self.env,
        )
        failure: Exception | None = None
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write, read_timeout_seconds=PATIENCE) as session,
        ):
            await session.initialize()
            try:
                yield Client(session)
            except Exception as error:
                failure = error
        # Raised out here so that a failed assertion arrives as itself. Inside,
        # the client's task groups would wrap it in an ExceptionGroup.
        if failure is not None:
            raise failure

    def let_days_pass(self, days: int, record: dict[str, Any]) -> None:
        """Make a record look ``days`` older, since a test cannot wait."""
        with closing(sqlite3.connect(self._data_file)) as db, db:
            changed = db.execute(
                "UPDATE doc_weights SET created_at = datetime(created_at, ?)"
                " WHERE doc_id = ?",
                (f"-{days} days", record["id"]),
            )
            if changed.rowcount != 1:
                raise RuntimeError(f"No stored score for record {record['id']}")

    def undo_the_search_update(self) -> None:
        """Give the records what the version before meaning-based search stored."""
        with closing(sqlite3.connect(self._data_file)) as db, db:
            allow = True  # It can't be given by name, which Ruff asks for.
            db.enable_load_extension(allow)
            sqlite_vec.load(db)
            old_vector = json.dumps([0.5] * 16 + [0.0] * 752)
            db.execute("UPDATE vec_documents SET embedding = ?", (old_vector,))
            db.execute("PRAGMA user_version = 0")

    @property
    def _data_file(self) -> Path:
        return self.data_dir / "tenants" / "default" / "data.sqlite"

    @property
    def _db_path(self) -> list[str]:
        return ["--db-path", str(self.data_dir / self.db_name)]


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
