"""The range of a reliability score, checked wherever one comes in (SPEC-007)."""

MIN_RELIABILITY = 0.0
MAX_RELIABILITY = 1.0


def reliability_schema(description: str) -> dict:
    """Return the JSON Schema of a tool argument that takes a reliability."""
    return {
        "type": "number",
        "minimum": MIN_RELIABILITY,
        "maximum": MAX_RELIABILITY,
        "description": description,
    }


def require_reliability(value: float, name: str) -> float:
    """Return ``value`` if it is a number in the range.

    Raises:
        ValueError: if it isn't, naming it by ``name``.
    """
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    # NaN fails both comparisons, so it is refused as well.
    if not is_number or not MIN_RELIABILITY <= value <= MAX_RELIABILITY:
        raise ValueError(
            f"{name} has to be a number from {MIN_RELIABILITY} to {MAX_RELIABILITY}, "
            f"not {value!r}."
        )
    return value
