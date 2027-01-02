"""The one way to store a record (SPEC-012, STORY-002).

Every record goes through :func:`write_record`, whether a caller sent it with
``submit_structured`` or a plugin made it from a document. So every record fits the
schema of its type, can be searched if its type says by what, starts with its
reliability, and replaces the one that it is a new version of.
"""

import json
from collections.abc import Sequence
from typing import Any

from jsonschema import Draft202012Validator

from team_mind_mcp.embedding import content_hash, embed_text
from team_mind_mcp.json_types import JsonObject, JsonSchema, is_json_object
from team_mind_mcp.plugins import IngestionContext, RecordTypeSpec
from team_mind_mcp.reliability import require_reliability
from team_mind_mcp.storage import RecordDraft, RecordKey, StorageAdapter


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
        version.id for version in storage.lookup_existing_docs(uri, plugin, record_type)
    ]
    if context is not None:
        for doc_id in context.previous_doc_ids:
            if doc_id in matching_ids:
                return doc_id
    return matching_ids[0] if matching_ids else None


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
    # 1, 3 and 4: before any write, and before the embedding, which takes a while.
    draft = prepare_record(
        RecordKey(uri, spec.plugin, record_type),
        payload,
        spec,
        reliability_hint=reliability_hint,
    )

    # 2. Embedding (optional, driven by the declared embed_source).
    text = text_to_embed(payload, spec)
    if text is None:
        vector = None
    elif vector is None:
        vector = embed_text(text)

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
                    content_hash=draft.content_hash,
                    plugin_version=plugin_version,
                    semantic_type=semantic_type,
                    media_type=media_type,
                    parent_id=parent_id,
                )
            else:
                storage.update_metadata(
                    existing_id,
                    payload,
                    content_hash=draft.content_hash,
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
            content_hash=draft.content_hash,
            plugin_version=plugin_version or "0.0.0",
            semantic_type=semantic_type or "",
            media_type=media_type or "",
            initial_score=draft.starting_score,
        )
    return storage.save_metadata_record(
        uri,
        payload,
        plugin=spec.plugin,
        record_type=record_type,
        parent_id=parent_id,
        decay_half_life_days=spec.decay_half_life_days,
        content_hash=draft.content_hash,
        plugin_version=plugin_version or "0.0.0",
        semantic_type=semantic_type or "",
        media_type=media_type or "",
        initial_score=draft.starting_score,
    )
