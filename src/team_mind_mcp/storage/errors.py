"""What can go wrong in any store."""


class TenantNotFoundError(ValueError):
    """There is no tenant with this id."""


class SourceChangedError(Exception):
    """Another program stored a source since it was last looked at."""
