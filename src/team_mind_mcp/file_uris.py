"""The addresses that documents are read from and stored under."""

import errno
import os
import re
import stat
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit, urlunsplit


def files_in(
    folder: Path,
    unreadable: dict[Path, OSError],
    *,
    recursive: bool = True,
    is_left_out: Callable[[Path], bool] | None = None,
) -> Iterator[Path]:
    """List the files in a folder.

    Links to other folders are not followed, and links that lead nowhere are skipped.

    Args:
        folder: The folder to look in.
        unreadable: Filled with each subfolder that can't be listed and each file
            that can't be looked up, and with the reason.
        recursive: Whether to look in the subfolders too.
        is_left_out: Whether to skip a file, or a folder with all that it holds.
            Without it, nothing is skipped.
    """

    def note(error: OSError) -> None:
        unreadable[Path(error.filename)] = error

    def is_wanted(path: Path) -> bool:
        return is_left_out is None or not is_left_out(path)

    for parent, folders, names in os.walk(folder, onerror=note):
        folders[:] = [
            name for name in folders if recursive and is_wanted(Path(parent, name))
        ]
        for path in (Path(parent, name) for name in names):
            try:
                if is_wanted(path) and _is_file(path):
                    yield path
            except OSError as error:
                unreadable[path] = error


def _is_file(path: Path) -> bool:
    """Do what ``Path.is_file`` does until Python 3.14, which hides every error."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return False
        raise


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
    name the same file, so both have to give the same document. The same goes for
    a path through ``..`` or a linked folder. A link to a file is a document of its
    own, though, because its name tells how to read it. The result is spelled as
    :meth:`pathlib.Path.as_uri` spells it. Any other URI, and one that names no
    absolute path on this computer, is returned unchanged.
    """
    if not uri.lower().startswith("file:"):
        return uri
    try:
        path = path_from_uri(uri)
        if not path.is_absolute():
            return uri
        # Unlike Path.resolve, this accepts links that lead in a circle.
        path = Path(os.path.realpath(path.parent), path.name)
    except ValueError:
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


def addresses_to_try(uri: str) -> list[list[str]]:
    """Return where to look for what a URI names, in groups of spellings of one address.

    The URI itself comes first. What it can be a part of follows, from the nearest to
    the whole file or page. A segment of a text that was sent in for a part, such as
    ``file:///a.md#part#chunk-1``, belongs to ``file:///a.md#part``, and that to
    ``file:///a.md``. Any other address, which only names a text that was sent in, is
    part of nothing.
    """
    canonical = canonical_uri(uri)
    whole = source_uri(uri)
    enclosing: list[str] = []
    address = canonical
    while whole != address and "#" in address:
        address = address.rpartition("#")[0]
        enclosing.append(address)
    if whole != address:
        enclosing.append(whole)
    spellings = [uri] if uri == canonical else [canonical, uri]
    return [spellings, *([address] for address in enclosing)]
