"""Media type utilities for the team-mind ingestion pipeline.

Public API:
    MEDIA_TYPE_MAP  -- mapping from file extension (with leading dot) to MIME type
    get_media_type  -- resolve a URI to its MIME type string
    normalize_media_type -- drop case and parameters from a declared MIME type
    filter_uris_by_media_type -- keep only URIs whose media type is in a supported list
"""

from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlparse

MEDIA_TYPE_MAP: dict[str, str] = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".json": "application/json",
    ".java": "text/x-java",
    ".py": "text/x-python",
    ".xml": "application/xml",
    ".yaml": "application/x-yaml",
    ".yml": "application/x-yaml",
    ".csv": "text/csv",
}

_FALLBACK = "application/octet-stream"


def get_media_type(uri: str) -> str:
    """Return the MIME type for a URI based on its file extension.

    Works for both ``file:///path/to/file.md`` and ``http://host/path/file.md``
    style URIs.  URIs with no recognised extension (including bare HTTP URLs
    without a path extension) return ``"application/octet-stream"``.

    Args:
        uri: The URI whose media type should be determined.

    Returns:
        A MIME type string, e.g. ``"text/markdown"``.
    """
    parsed = urlparse(uri)
    suffix = Path(parsed.path).suffix.lower()
    return MEDIA_TYPE_MAP.get(suffix, _FALLBACK)


def normalize_media_type(media_type: str) -> str:
    """Return a declared media type in the form processors list them.

    Drops parameters and case, so ``"Text/Markdown; charset=utf-8"`` matches a
    processor that accepts ``"text/markdown"``.
    """
    return media_type.split(";", 1)[0].strip().lower()


def filter_uris_by_media_type(
    uris: list[str],
    supported: list[str] | None,
    declared: dict[str, str] | None = None,
) -> list[str]:
    """Filter a list of URIs to those whose media type is in *supported*.

    Args:
        uris: The full list of candidate URIs.
        supported: A list of accepted MIME type strings, or ``None`` to accept
            all URIs without filtering. ``"text/*"`` accepts every text type.
        declared: Optional per-URI declared media types (e.g. for inline
            by-value content whose URI carries no file extension). When a URI is
            present here its declared media type is used; otherwise the media
            type is resolved from the URI extension via :func:`get_media_type`.

    Returns:
        The subset of *uris* whose media type appears in *supported*, preserving
        original order.  If *supported* is ``None``, returns *uris* unchanged.
    """
    if supported is None:
        return list(uris)
    declared = declared or {}
    return [
        uri
        for uri in uris
        if any(
            fnmatchcase(declared.get(uri) or get_media_type(uri), accepted)
            for accepted in supported
        )
    ]
