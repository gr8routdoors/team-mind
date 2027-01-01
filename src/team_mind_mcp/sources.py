"""Reads the text of a document from the place that its URI names."""

import asyncio
import time
from http.client import HTTPResponse
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from team_mind_mcp.file_uris import path_from_uri

_SECONDS_TO_WAIT = 30
_MOST_BYTES = 20_000_000
_BLOCK = 65_536
_HTML = ("text/html", "application/xhtml+xml")
_ALLOWED_IN_ADDRESS = "/:@!$&'()*+,;=~?%"


async def read_source(uri: str, *, accept_html: bool = True) -> str:
    """Return the text of a local file or a web page.

    A web page is decoded as its server says, and as UTF-8 if it doesn't say.

    Args:
        uri: Where the document is.
        accept_html: Whether HTML is a possible kind for the document. If it isn't,
            a site that answers with HTML sent something else, often a page to
            sign in on.

    Raises:
        Exception: The source could not be reached, or does not hold text. The
            kind depends on what went wrong.
    """
    # Reading waits on a disk or another server, so it is kept off the event loop.
    return await asyncio.to_thread(_read, uri, accept_html=accept_html)


def _read(uri: str, *, accept_html: bool) -> str:
    scheme = urlsplit(uri).scheme
    if scheme == "file":
        return path_from_uri(uri).read_bytes().decode("utf-8")
    if scheme in ("http", "https"):
        return _read_web_page(uri, accept_html=accept_html)
    raise ValueError(f"neither a file nor a web page: {uri}")


def _read_web_page(address: str, *, accept_html: bool) -> str:
    deadline = time.monotonic() + _SECONDS_TO_WAIT
    # Many sites refuse the name that urllib gives itself.
    request = Request(_encode(address), headers={"User-Agent": "team-mind-mcp"})
    with urlopen(request, timeout=_SECONDS_TO_WAIT) as page:
        if not accept_html and page.headers.get_content_type() in _HTML:
            raise ValueError("the site sent an HTML page in place of the document")
        content = _download(page, deadline)
        return content.decode(page.headers.get_content_charset() or "utf-8")


def _encode(address: str) -> str:
    """Write an address, with any accents and spaces in it, as HTTP needs it."""
    parts = urlsplit(address)
    if "@" in parts.netloc:
        raise ValueError("a web address that holds a user name can't be read")
    host, colon, port = parts.netloc, "", ""
    if not host.isascii():
        host, colon, port = host.partition(":")
        host = host.encode("idna").decode("ascii")
    encoded = parts._replace(
        netloc=host + colon + port,
        path=quote(parts.path, safe=_ALLOWED_IN_ADDRESS),
        query=quote(parts.query, safe=_ALLOWED_IN_ADDRESS),
    )
    return urlunsplit(encoded)


def _download(page: HTTPResponse, deadline: float) -> bytes:
    """Return a page's content, unless it is endless or arrives in part."""
    content = bytearray()
    while block := page.read1(_BLOCK):
        content += block
        if len(content) > _MOST_BYTES:
            raise ValueError(f"it is larger than {_MOST_BYTES // 1_000_000} MB")
        if time.monotonic() > deadline:
            raise TimeoutError(f"it took longer than {_SECONDS_TO_WAIT} seconds")
    if page.length:
        raise ConnectionError("the site closed the connection halfway")
    return bytes(content)
