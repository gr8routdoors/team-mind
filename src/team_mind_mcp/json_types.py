"""Names for the JSON that comes from callers, plugins and the database."""

from typing import Any, TypeAlias, TypeGuard

# A JSON object, such as a record's payload, which is stored as its metadata.
JsonObject: TypeAlias = dict[str, Any]

# A JSON object that describes others.
JsonSchema: TypeAlias = dict[str, Any]


def is_json_object(value: object) -> TypeGuard[JsonObject]:
    """Whether a value is a JSON object, whose keys are always strings."""
    return isinstance(value, dict)


def is_json_array(value: object) -> TypeGuard[list[Any]]:
    """Whether a value is a JSON array, whatever its items are."""
    return isinstance(value, list)
