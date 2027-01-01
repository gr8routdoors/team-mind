"""Canonical validated write path for records (SPEC-012, STORY-002).

Every record — pushed externally via ``submit_structured`` or written by a
plugin refining raw input — goes through :func:`write_record`. It is the single
write choke point: it validates the payload against the record type's JSON
Schema, embeds (when an ``embed_source`` is declared), hashes, seeds reliability,
and writes idempotently. This prevents write-sprawl (the framework writing one
way, plugins another) and makes schema enforcement universal and free.
"""

import json
from collections.abc import Sequence
from typing import Any

from jsonschema import Draft202012Validator

from team_mind_mcp.embedding import content_hash, embed_text
from team_mind_mcp.ingestion import IngestionContext
from team_mind_mcp.json_types import JsonObject, JsonSchema, is_json_object
from team_mind_mcp.reliability import require_reliability
from team_mind_mcp.server import RecordTypeSpec
from team_mind_mcp.storage import StorageAdapter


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
    """Validate ``payload`` against a JSON Schema.

    Returns an empty list when valid, else a stable, sorted list of structured
    error strings (``"<path>: <message>"``, or just the message for root errors).
    """
    validator = Draft202012Validator(schema)
    errors = sorted(
        validator.iter_errors(payload),
        key=lambda e: (list(e.absolute_path), e.message),
    )
    formatted: list[str] = []
    for err in errors:
        path = ".".join(str(p) for p in err.absolute_path)
        formatted.append(f"{path}: {err.message}" if path else err.message)
    return formatted


def _resolve_field_path(payload: JsonObject, path: str) -> Any:
    """Resolve a dotted field path against the payload; None if any part misses."""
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


def _canonical_json(payload: JsonObject) -> str:
    """Stable JSON serialization for hashing (key order independent)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _resolve_existing_doc_id(
    storage: StorageAdapter,
    uri: str,
    plugin: str,
    record_type: str,
    context: IngestionContext | None,
) -> int | None:
    """Find the doc_id to update, if any.

    Identity is always ``(uri, plugin, record_type)``. A pipeline-built context
    is per URI, so its ``previous_doc_ids`` can hold rows of the plugin's other
    record types, or rows of a parent URI when a segment is being written. A
    context id is therefore used only when it is one of the matching rows.
    """
    matching_ids = [
        doc["id"] for doc in storage.lookup_existing_docs(uri, plugin, record_type)
    ]
    if context is not None:
        for doc_id in context.previous_doc_ids:
            if doc_id in matching_ids:
                return doc_id
    return matching_ids[0] if matching_ids else None


def write_record(
    storage: StorageAdapter | None,
    record_type: str,
    payload: JsonObject,
    uri: str,
    *,
    spec: RecordTypeSpec,
    reliability_hint: float | None = None,
    context: IngestionContext | None = None,
    parent_id: int | None = None,
    semantic_type: str | None = None,
    media_type: str | None = None,
    plugin_version: str | None = None,
    vector: Sequence[float] | None = None,
) -> int:
    """Canonical record write. Owns, in order:

    1. VALIDATION (always): validate ``payload`` against ``spec.schema``; on
       failure raise :class:`RecordValidationError` and write NOTHING.
    2. Embedding: if ``spec.embed_source`` is set, embed the concatenated text
       from those field paths (768-d); else no vector. That takes a moment, and
       locks out other writers inside a transaction. So a plugin that stores many
       records at once embeds their :func:`text_to_embed` beforehand, and passes
       each one's ``vector``.
    3. content_hash over the canonical payload.
    4. Reliability ladder: ``reliability_hint`` → ``spec.default_reliability`` → 0.0.
       One outside 0.0 to 1.0 raises :class:`ValueError` and writes NOTHING.
    5. Idempotency: INSERT a new doc, or UPDATE the existing one in place
       (preserving doc_id + earned weight), keyed on ``(uri, plugin, record_type)``
       through ``context`` / storage lookup.
    6. Store the payload 1:1 as ``metadata``. Return the doc_id.

    The record type's ``decay_half_life_days`` is copied onto the weight row on
    INSERT and on UPDATE (ADR-003), so a changed declaration reaches a record when
    it is next written. The rest of the weight row is preserved on UPDATE, so
    ``reliability_hint`` has no effect then.

    ``semantic_type``, ``media_type``, ``plugin_version`` and ``parent_id`` are
    envelope fields written to the row. Omitted (None) they are stored as
    empty/``"0.0.0"``/NULL on INSERT and left as they are on UPDATE, so the
    structured-push path (which carries no input ``semantic_type``) needs none
    of them, while the raw-ingestion path (e.g. MarkdownPlugin) passes real
    values so rows stay current for scoped retrieval and version checks.

    ``storage`` is None in a pipeline that was built without one. Then there is
    nowhere to write to, and that raises :class:`RuntimeError`.
    """
    # 1. VALIDATION — always, before any write.
    errors = validate_record(payload, spec.schema)
    if errors:
        raise RecordValidationError(record_type, errors)

    # 2. Embedding (optional, driven by the declared embed_source).
    text = text_to_embed(payload, spec)
    if text is None:
        vector = None
    elif vector is None:
        vector = embed_text(text)

    # 3. content_hash over the payload.
    payload_hash = content_hash(_canonical_json(payload))

    # 4. Reliability seeding ladder (SPEC-007).
    if reliability_hint is not None:
        initial_score = require_reliability(reliability_hint, "reliability_hint")
    elif spec.default_reliability is not None:
        initial_score = require_reliability(
            spec.default_reliability, "default_reliability"
        )
    else:
        initial_score = 0.0

    # 5. Idempotency — update in place when a prior doc exists, else insert.
    if storage is None:
        raise RuntimeError("There is no storage to write the record to")
    existing_id = _resolve_existing_doc_id(
        storage, uri, spec.plugin, record_type, context
    )

    if existing_id is not None:
        with storage.transaction():
            if vector is not None:
                storage.update_payload(
                    existing_id,
                    payload,
                    vector,
                    content_hash=payload_hash,
                    plugin_version=plugin_version,
                    semantic_type=semantic_type,
                    media_type=media_type,
                    parent_id=parent_id,
                )
            else:
                storage.update_metadata(
                    existing_id,
                    payload,
                    content_hash=payload_hash,
                    plugin_version=plugin_version,
                    semantic_type=semantic_type,
                    media_type=media_type,
                    parent_id=parent_id,
                    drop_vector=True,
                )
            storage.set_decay_half_life(existing_id, spec.decay_half_life_days)
        return existing_id

    # 6. INSERT — payload stored 1:1 as metadata; envelope fields on the row.
    if vector is not None:
        return storage.save_payload(
            uri,
            payload,
            vector,
            plugin=spec.plugin,
            record_type=record_type,
            parent_id=parent_id,
            decay_half_life_days=spec.decay_half_life_days,
            content_hash=payload_hash,
            plugin_version=plugin_version or "0.0.0",
            semantic_type=semantic_type or "",
            media_type=media_type or "",
            initial_score=initial_score,
        )
    return storage.save_metadata_record(
        uri,
        payload,
        plugin=spec.plugin,
        record_type=record_type,
        parent_id=parent_id,
        decay_half_life_days=spec.decay_half_life_days,
        content_hash=payload_hash,
        plugin_version=plugin_version or "0.0.0",
        semantic_type=semantic_type or "",
        media_type=media_type or "",
        initial_score=initial_score,
    )
