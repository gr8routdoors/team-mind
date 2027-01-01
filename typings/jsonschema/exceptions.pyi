from collections.abc import Iterable, Sequence

class SchemaError(Exception):
    message: str

class ValidationError(Exception):
    message: str
    @property
    def absolute_path(self) -> Sequence[str | int]: ...

def best_match(errors: Iterable[ValidationError]) -> ValidationError | None: ...
