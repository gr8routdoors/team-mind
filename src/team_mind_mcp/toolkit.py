"""The one way to store a record (SPEC-012, STORY-002).

Every record goes through :func:`prepare_record`, whether a caller sent it with
``submit_structured`` or a plugin made it from a document. Then :func:`write_record`
stores it, or ``store_sources`` with the other segments of its source. So every record
fits the schema of its type, can be searched if its type says by what, starts with its
reliability, and replaces the one that it is a new version of.
"""

import json
from dataclasses import replace
from typing import Any

from jsonschema import Draft202012Validator

from team_mind_mcp.embedding import content_hash, embed_text
from team_mind_mcp.json_types import JsonObject, JsonSchema, is_json_object
from team_mind_mcp.plugins import RecordTypeSpec
from team_mind_mcp.reliability import require_reliability
from team_mind_mcp.storage import (
    RecordDraft,
    RecordId,
    RecordKey,
    RecordStore,
    Vector,
)


class RecordValidationError(ValueError):
    """Raised when a payload fails JSON Schema validation. Nothing is written.

    ``errors`` carries the structured error strings from :func:`validate_record`.
    """

    def __init__(self, record_type: str, errors: list[str]):
        self.record_type = record_type
        self.errors = errors
        super().__init__(
            f"Record '{record_type}' failed validation: " + "; ".join(errors)
        )


def validate_record(payload: object, schema: JsonSchema) -> list[str]:
    """Return what a JSON Schema finds wrong with a payload, sorted by path.

    Each error reads ``"<path>: <message>"``, or only the message if it is about the
    payload as a whole. The list is empty if the payload is valid.
    """
    errors = sorted(
        Draft202012Validator(schema).iter_errors(payload),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    messages: list[str] = []
    for error in errors:
        path = ".".join(str(part) for part in error.absolute_path)
        messages.append(f"{path}: {error.message}" if path else error.message)
    return messages


def _resolve_field_path(payload: JsonObject, path: str) -> Any:
    """Return what is at a dotted path in the payload, or None if nothing is."""
    current: Any = payload
    for part in path.split("."):
        if is_json_object(current) and part in current:
            current = current[part]
        else:
            return None
    return current


def text_to_embed(payload: JsonObject, spec: RecordTypeSpec) -> str | None:
    """Return the text that a record is found by, or None if it has no such text.

    It joins what is at each field path in ``spec.embed_source``, in order.
    """
    if not spec.embed_source:
        return None
    parts: list[str] = []
    for path in spec.embed_source:
        value = _resolve_field_path(payload, path)
        if value is not None:
            parts.append(value if isinstance(value, str) else str(value))
    return " ".join(parts)


def canonical_json(payload: JsonObject) -> str:
    """The payload as JSON that is the same whatever order its keys are in."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def prepare_record(
    key: RecordKey,
    payload: JsonObject,
    spec: RecordTypeSpec,
    *,
    reliability_hint: float | None = None,
    semantic_type: str | None = None,
    media_type: str | None = None,
    plugin_version: str | None = None,
) -> RecordDraft:
    """Make a payload ready to be stored, except for its vector, which takes longer.

    A record starts with the reliability that its sender gives it, or else with that of
    its type, or else with 0. What is None below that stays as it is in a record that is
    stored already.

    Raises:
        RecordValidationError: The payload doesn't fit the schema of its type.
        ValueError: The reliability isn't between 0 and 1.
    """
    errors = validate_record(payload, spec.schema)
    if errors:
        raise RecordValidationError(key.record_type, errors)

    starting_score = 0.0
    if reliability_hint is not None:
        starting_score = require_reliability(reliability_hint, "reliability_hint")
    elif spec.default_reliability is not None:
        starting_score = require_reliability(
            spec.default_reliability, "default_reliability"
        )

    return RecordDraft(
        key=key,
        metadata=payload,
        content_hash=content_hash(canonical_json(payload)),
        plugin_version=plugin_version,
        semantic_type=semantic_type,
        media_type=media_type,
        starting_score=starting_score,
        half_life_days=spec.decay_half_life_days,
    )


async def write_record(
    records: RecordStore | None,
    record_type: str,
    payload: JsonObject,
    uri: str,
    *,
    spec: RecordTypeSpec,
    reliability_hint: float | None = None,
    parent_id: RecordId | None = None,
    semantic_type: str | None = None,
    media_type: str | None = None,
    plugin_version: str | None = None,
    vector: Vector | None = None,
) -> RecordId:
    """Check a record, and store it in place of the one that it is a new version of.

    That is the one with the same URI, plugin and record type. It keeps its id, its
    score and its ratings, so the reliability only counts for a new record. Whatever
    half-life the record type declares now is taken over each time (ADR-003).

    Args:
        records: Where to store it. That is None in a pipeline without a store.
        record_type: The name of its type.
        payload: What the record says. It is stored as it is.
        uri: What the record is about, or where it is from.
        spec: Its type, which has the plugin that the record belongs to.
        reliability_hint: How far the sender trusts it, from 0 to 1.
        parent_id: The document that it is a segment of. For this one and the next
            three, None leaves a stored record as it is.
        semantic_type: What the source means.
        media_type: The format of the source.
        plugin_version: The version of the plugin that made the record.
        vector: The vector of its :func:`text_to_embed`, if that is made already.
            Otherwise it is made here, which holds up everything else for a moment.
            A type that names no text to search by never gets one.
            A plugin that stores many records makes them beforehand.

    Returns:
        The id of the record.

    Raises:
        RecordValidationError: The payload doesn't fit the schema of its type.
        ValueError: The reliability isn't between 0 and 1, or the parent isn't there.
        RuntimeError: There is no store.
    """
    draft = prepare_record(
        RecordKey(uri, spec.plugin, record_type),
        payload,
        spec,
        reliability_hint=reliability_hint,
        semantic_type=semantic_type,
        media_type=media_type,
        plugin_version=plugin_version,
    )
    text = text_to_embed(payload, spec)
    if text is None:
        vector = None
    elif vector is None:
        vector = embed_text(text)

    if records is None:
        raise RuntimeError("There is no storage to write the record to")
    return await records.save(replace(draft, vector=vector, parent_id=parent_id))
