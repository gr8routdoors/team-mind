"""The addresses that documents are read from and stored under."""

import os
import re
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit, urlunsplit


def path_from_uri(uri: str) -> Path:
    """Return the path that a ``file:`` URI names.

    Decodes percent escapes, so ``file:///my%20notes.md`` and
    ``file:///my notes.md`` both give ``/my notes.md``. A ``#`` or a ``?`` in a
    name has to be escaped, because it ends the path otherwise.

    Raises:
        ValueError: The URI is malformed, or names a file on another computer.
    """
    parts = urlsplit(uri)
    if parts.netloc.lower() not in ("", "localhost"):
        raise ValueError(f"Not a path on this computer: {uri}")
    path = os.fsdecode(unquote_to_bytes(parts.path))
    if path.startswith("/"):
        path = "/" + path.lstrip("/")  # Two slashes would start a host name.
    return Path(path)


def canonical_uri(uri: str) -> str:
    """Return the one spelling of a file URI that documents are stored under.

    A path with a space or an accent can be written escaped or as it is. Both
    name the same file, so both have to give the same document. The result is
    spelled as :meth:`pathlib.Path.as_uri` spells it. Any other URI, and one
    that names no absolute path on this computer, is returned unchanged.
    """
    if not uri.lower().startswith("file:"):
        return uri
    try:
        path = path_from_uri(uri)
    except ValueError:
        return uri
    if not path.is_absolute():
        return uri
    parts = urlsplit(uri)
    suffix = urlunsplit(("", "", "", parts.query, parts.fragment))
    return path.as_uri() + suffix


def source_uri(uri: str) -> str:
    """Return the address of the whole file or page that a URI leads to.

    A ``#`` names a part of it, such as a segment that a search found. Reading that
    address gives the whole source, so it has to be stored as the source. Nor does a
    ``?`` change which file is read. Any other address, which only names a text that
    was sent in, is returned as :func:`canonical_uri` returns it.
    """
    address = canonical_uri(uri)
    if address.lower().startswith("file:"):
        return re.split("[?#]", address, maxsplit=1)[0]
    if address.lower().startswith(("http:", "https:")):
        return address.partition("#")[0]
    return address
