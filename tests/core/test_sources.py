"""Tests for reading a document from the place that its URI names."""

import asyncio
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from team_mind_mcp.sources import read_source

RELEASED = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        """Answer with the path that was asked for, as each address says."""
        if self.path == "/slow":
            RELEASED.wait(10)
        charset = "latin-1" if self.path.startswith("/latin") else "utf-8"
        stated = f"; charset={charset}" if charset == "latin-1" else ""
        self.send_response(200)
        self.send_header("Content-Type", f"text/markdown{stated}")
        self.end_headers()
        self.wfile.write(f"Café {self.path}".encode(charset))

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), _Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


@pytest.mark.parametrize(
    "address, asked_for",
    [
        ("/utf8.md", "/utf8.md"),
        ("/latin.md", "/latin.md"),
        ("/my notes é.md?q=a b", "/my%20notes%20%C3%A9.md?q=a%20b"),
        ("/my%20notes.md?a=1&b=%26#part", "/my%20notes.md?a=1&b=%26"),
    ],
)
@pytest.mark.asyncio
async def test_a_web_page_is_asked_for_and_decoded(site, address, asked_for):
    # Given an address as a person may write it
    # When it is read
    text = await read_source(site + address)

    # Then the right page was asked for, and its accents survive
    assert text == f"Café {asked_for}"


@pytest.mark.asyncio
async def test_a_slow_site_does_not_hold_up_other_work(site):
    # Given a page that arrives only once other work was done
    RELEASED.clear()
    reading = asyncio.create_task(read_source(f"{site}/slow"))

    # When other work runs meanwhile
    await asyncio.sleep(0.1)
    assert not reading.done()
    RELEASED.set()

    # Then the page is still read
    assert await reading == "Café /slow"


@pytest.mark.asyncio
async def test_other_kinds_of_address_are_refused():
    # Given an address that is neither a file nor a web page
    # When it is read
    # Then it is refused
    with pytest.raises(ValueError, match="neither a file nor a web page"):
        await read_source("ftp://127.0.0.1/notes.md")
