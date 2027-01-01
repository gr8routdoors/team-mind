"""The part of Hugging Face Hub that Team Mind uses. Its own types are incomplete."""

def hf_hub_download(repo_id: str, filename: str, *, revision: str) -> str: ...
def try_to_load_from_cache(
    repo_id: str, filename: str, *, revision: str
) -> str | object | None:
    """Return the file's path, or anything else if it isn't here."""
