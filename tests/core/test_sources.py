"""Reading a document from the place that its URI names."""

import asyncio
import threading
from collections.abc import Iterator
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NoReturn
from urllib.request import Request, urlopen

import pytest

from team_mind_mcp.sources import read_source

RELEASED = threading.Event()


class SampleSite(BaseHTTPRequestHandler):
    """Answers with the path that was asked for, in the way that the path names."""

    def do_GET(self) -> None:
        if self.path == "/slow":
            RELEASED.wait(10)
        content_type = {
            "/latin.md": "text/markdown; charset=latin-1",
            "/unstated.md": "text/markdown; charset=",
            "/sign-in.md": "text/html; charset=utf-8",
        }.get(self.path, "text/markdown")
        encoding = "latin-1" if self.path == "/latin.md" else "utf-8"
        content = f"Café {self.path}".encode(encoding)
        missing = 1 if self.path == "/broken.md" else 0
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content) + missing))
        self.end_headers()
        self.wfile.write(content)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Leave the terminal to the tests."""


@pytest.fixture
def site() -> Iterator[str]:
    """The address of a running web site."""
    with ThreadingHTTPServer(("127.0.0.1", 0), SampleSite) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


@pytest.mark.parametrize(
    ("address", "asked_for"),
    [
        ("/utf8.md", "/utf8.md"),
        ("/latin.md", "/latin.md"),
        ("/unstated.md", "/unstated.md"),
        ("/my notes é.md?q=a b", "/my%20notes%20%C3%A9.md?q=a%20b"),
        ("/my%20notes.md?a=1&b=%26#part", "/my%20notes.md?a=1&b=%26"),
    ],
)
@pytest.mark.asyncio
async def test_a_web_page_is_asked_for_and_decoded(
    site: str, address: str, asked_for: str
) -> None:
    # Given an address as a person may write it
    # When it is read
    text = await read_source(site + address)

    # Then the right page was asked for, and its accents survive
    assert text == f"Café {asked_for}"


@pytest.mark.asyncio
async def test_a_slow_site_does_not_hold_up_other_work(site: str) -> None:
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
async def test_other_kinds_of_address_are_refused() -> None:
    # Given an address that is neither a file nor a web page
    # When it is read, then it is refused
    with pytest.raises(ValueError, match="neither a file nor a web page"):
        await read_source("ftp://127.0.0.1/notes.md")


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        ("/sign-in.md", "HTML page in place of the document"),
        ("/broken.md", "closed the connection halfway"),
    ],
)
@pytest.mark.asyncio
async def test_what_is_not_the_document_is_refused(
    site: str, page: str, reason: str
) -> None:
    # Given a site that sends something other than the whole document
    # When it is read, then the reason is told
    with pytest.raises((ValueError, OSError), match=reason):
        await read_source(site + page, accept_html=False)


@pytest.mark.asyncio
async def test_html_is_read_for_a_document_that_may_be_html(site: str) -> None:
    # Given a page in HTML
    # When a document that may be HTML is read from it, then its text comes back
    assert await read_source(f"{site}/sign-in.md") == "Café /sign-in.md"


@pytest.mark.asyncio
async def test_a_page_that_is_too_large_is_given_up(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a page with more bytes than are read
    monkeypatch.setattr("team_mind_mcp.sources._MOST_BYTES", 5)

    # When it is read, then it is given up
    with pytest.raises(ValueError, match="larger than"):
        await read_source(f"{site}/long.md")


@pytest.mark.asyncio
async def test_a_page_that_keeps_coming_is_given_up(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a site that answers, but not within the time that is waited for a page
    def answer(request: Request, timeout: float) -> HTTPResponse:
        del timeout
        return urlopen(request, timeout=10)

    monkeypatch.setattr("team_mind_mcp.sources.urlopen", answer)
    monkeypatch.setattr("team_mind_mcp.sources._SECONDS_TO_WAIT", 0)

    # When the page is read, then it is given up
    with pytest.raises(TimeoutError, match="took longer than"):
        await read_source(f"{site}/long.md")


@pytest.mark.asyncio
async def test_a_password_in_an_address_is_not_repeated() -> None:
    # Given an address with a password in it
    # When it is read, then it is refused without repeating the password
    with pytest.raises(ValueError, match="user name") as refusal:
        await read_source("http://ann:secret@127.0.0.1/notes.md")
    assert "secret" not in str(refusal.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        ("http://münchen.example/a", "http://xn--mnchen-3ya.example/a"),
        ("http://büro:8080/a", "http://xn--bro-hoa:8080/a"),
        ("http://[::1]:8080/a", "http://[::1]:8080/a"),
    ],
)
async def test_a_site_name_may_have_accents(
    monkeypatch: pytest.MonkeyPatch, typed: str, sent: str
) -> None:
    # Given a network that only notes the addresses that are asked for
    asked: list[str] = []

    def note(request: Request, timeout: float) -> NoReturn:
        del timeout
        asked.append(request.full_url)
        raise ConnectionError("there is no network")

    monkeypatch.setattr("team_mind_mcp.sources.urlopen", note)

    # When a page is read
    with pytest.raises(ConnectionError):
        await read_source(typed)

    # Then its site is asked for by the name that name servers know
    assert asked == [sent]
