"""Reads the text of a document from the place that its URI names."""

import asyncio
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from team_mind_mcp.file_uris import path_from_uri

_SECONDS_TO_WAIT = 30
_ALLOWED_IN_ADDRESS = "/:@!$&'()*+,;=~?%"


async def read_source(uri: str) -> str:
    """Return the text of a local file or a web page.

    A web page is decoded as its server says, and as UTF-8 if it doesn't say.

    Raises:
        Exception: The source could not be reached, or does not hold text. The
            kind depends on what went wrong.
    """
    # Reading waits on a disk or another server, so it is kept off the event loop.
    return await asyncio.to_thread(_read, uri)


def _read(uri: str) -> str:
    scheme = urlsplit(uri).scheme
    if scheme == "file":
        return path_from_uri(uri).read_bytes().decode("utf-8")
    if scheme in ("http", "https"):
        return _read_web_page(uri)
    raise ValueError(f"neither a file nor a web page: {uri}")


def _read_web_page(address: str) -> str:
    parts = urlsplit(address)
    # A person may type or paste spaces and accents, which HTTP does not carry.
    encoded = parts._replace(
        path=quote(parts.path, safe=_ALLOWED_IN_ADDRESS),
        query=quote(parts.query, safe=_ALLOWED_IN_ADDRESS),
    )
    # Many sites refuse the name that urllib gives itself.
    request = Request(urlunsplit(encoded), headers={"User-Agent": "team-mind-mcp"})
    with urlopen(request, timeout=_SECONDS_TO_WAIT) as page:
        return page.read().decode(page.headers.get_content_charset("utf-8"))
