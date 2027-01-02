"""What can go wrong in any store."""


class SourceChangedError(Exception):
    """Raised when another program stored a source since it was last looked at."""
