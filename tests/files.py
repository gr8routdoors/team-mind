"""Files for a test to ingest."""

from pathlib import Path


def write_file(path: Path, text: str) -> str:
    """Write a text file, and return the URI to ingest it by."""
    path.write_text(text, encoding="utf-8")
    return path.as_uri()
