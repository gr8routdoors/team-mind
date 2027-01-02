"""What can go wrong in any store."""


class TenantNotFoundError(ValueError):
    """There is no tenant with this id."""


class RecordNotFoundError(ValueError):
    """There is no record with this id, or it isn't of the kind that is asked for."""


class SourceChangedError(Exception):
    """Another program stored a source since it was last looked at."""


class StorageError(Exception):
    """The database behind a store failed.

    The text is that of the database's own error, which is the ``__cause__``.
    """


class RecordTooLargeError(StorageError):
    """A record is larger than the store takes. Each takes at least 10 MB."""


def describe_error(error: BaseException) -> str:
    """Say what went wrong, with the kind of error in front.

    For a :class:`StorageError`, that is the kind of the database's own error.
    """
    kind = type(error)
    if isinstance(error, StorageError) and error.__cause__:
        kind = type(error.__cause__)
    return f"{kind.__name__}: {error}"
