"""
SPEC-012 / STORY-001: Mandatory schema and registration guards
SPEC-012 / STORY-005 / AC-004: The guards hold for every record type
"""

from typing import Any

import pytest
from stand_ins import StandInProcessor, StandInToolProvider, open_record_type

from team_mind_mcp.plugins import RecordTypeSpec
from team_mind_mcp.registry import PluginRegistry


def _assert_nothing_is_registered(registry: PluginRegistry) -> None:
    assert registry.get_tool_providers() == []
    assert registry.get_record_type_catalog() == []
    assert registry.get_submittable_spec("note") is None


def test_a_submittable_record_type_is_found_by_its_name(
    registry: PluginRegistry,
) -> None:
    """
    AC-001: Valid submittable record type registers
    AC-006: embed_source is optional
    """
    # Given a submittable record type that names nothing to search it by
    note = RecordTypeSpec(
        name="note",
        description="A note.",
        schema={"type": "object", "properties": {"text": {"type": "string"}}},
        submittable=True,
    )

    # When its plugin is registered
    registry.register(StandInToolProvider("notes", record_types=[note]))

    # Then it is found by its name, and says which plugin it belongs to
    assert registry.get_submittable_spec("note") is note
    assert note.plugin == "notes"
    assert note.embed_source is None


@pytest.mark.parametrize("submittable", [True, False])
@pytest.mark.parametrize(
    ("schema", "reason"),
    [
        pytest.param({}, "declares no schema", id="AC-002 empty"),
        pytest.param(
            {"name": {"type": "string"}},
            'must declare a schema with "type": "object"',
            id="bare property map",
        ),
        pytest.param(
            {"type": "string"},
            'must declare a schema with "type": "object"',
            id="not an object",
        ),
        pytest.param({"type": "strng"}, "invalid JSON Schema", id="unknown type"),
        pytest.param(
            {"type": "object", "required": "name"},
            "invalid JSON Schema",
            id="malformed keyword",
        ),
    ],
)
def test_a_schema_that_cannot_check_a_payload_is_refused(
    registry: PluginRegistry, schema: dict[str, Any], reason: str, *, submittable: bool
) -> None:
    """
    AC-002: Missing/empty schema is rejected
    STORY-005 / AC-004: Also for a record type that isn't submittable
    ADR-011: Every record type must ship a valid, non-empty schema
    """
    # Given a record type whose schema can't check a payload
    note = RecordTypeSpec("note", "A note.", schema, submittable=submittable)

    # When its plugin is registered, then the error names both and the reason
    label = "Record type 'note' of plugin 'careless'"
    with pytest.raises(ValueError, match=f"{label} .*{reason}"):
        registry.register(StandInToolProvider("careless", record_types=[note]))

    # And nothing of the plugin stays
    _assert_nothing_is_registered(registry)


@pytest.mark.parametrize(
    "envelope_field",
    [
        "uri",
        "id",
        "plugin",
        "record_type",
        "parent_id",
        "semantic_type",
        "media_type",
        "plugin_version",
        "content_hash",
        "vector",
        "tenant",
    ],
)
def test_an_envelope_field_in_a_submittable_schema_is_refused(
    registry: PluginRegistry, envelope_field: str
) -> None:
    """AC-003: Envelope field in schema is rejected"""
    # Given a submittable record type that declares a field of the record around it
    fields = {"text": {"type": "string"}, envelope_field: {"type": "string"}}
    note = RecordTypeSpec(
        name="note",
        description="A note.",
        schema={"type": "object", "properties": fields},
        submittable=True,
    )

    # When its plugin is registered, then the error names that field alone
    with pytest.raises(ValueError, match=rf"field\(s\) \['{envelope_field}'\]"):
        registry.register(StandInToolProvider(record_types=[note]))

    # And nothing of the plugin stays
    _assert_nothing_is_registered(registry)


def test_only_one_plugin_can_take_submissions_of_a_record_type(
    registry: PluginRegistry,
) -> None:
    """AC-004: Duplicate submittable declarer is rejected"""
    # Given a plugin that takes submissions of notes
    notes = open_record_type("note", submittable=True)
    registry.register(StandInToolProvider("first", record_types=[notes]))

    # When another plugin declares the same, then it is refused
    other_notes = open_record_type("note", submittable=True)
    with pytest.raises(ValueError, match=r"'note' is already declared .* 'first'"):
        registry.register(StandInToolProvider("second", record_types=[other_notes]))

    # And the first one still takes them, alone
    assert registry.get_submittable_spec("note") is notes
    assert registry.get_plugins_for_record_type("note") == ["first"]


def test_a_plugin_cannot_declare_a_submittable_record_type_twice(
    registry: PluginRegistry,
) -> None:
    # Given a plugin that declares notes as submittable twice
    twice = [open_record_type("note", submittable=True) for _ in range(2)]

    # When it is registered, then it is refused and nothing of it stays
    with pytest.raises(ValueError, match="more than once"):
        registry.register(StandInToolProvider(record_types=twice))
    _assert_nothing_is_registered(registry)


def test_several_plugins_can_produce_a_record_type_that_is_not_submittable(
    registry: PluginRegistry,
) -> None:
    """AC-005: Multiple non-submittable producers allowed"""
    # Given two plugins that each produce notes of their own
    for name in ("first", "second"):
        note = open_record_type("note")
        registry.register(StandInProcessor(name, record_types=[note]))

    # Then both are known to, and nobody can submit one
    assert registry.get_plugins_for_record_type("note") == ["first", "second"]
    assert registry.get_submittable_spec("note") is None


def test_the_rules_for_submissions_do_not_hold_for_other_record_types(
    registry: PluginRegistry,
) -> None:
    # Given a plugin that takes submissions of notes
    notes = open_record_type("note", submittable=True)
    registry.register(StandInToolProvider("first", record_types=[notes]))

    # When another one only produces notes, which have a field of the record around them
    other_notes = RecordTypeSpec(
        name="note",
        description="A note.",
        schema={"type": "object", "properties": {"uri": {"type": "string"}}},
    )
    registry.register(StandInProcessor("second", record_types=[other_notes]))

    # Then it is registered, and submissions still go to the first
    assert registry.get_plugins_for_record_type("note") == ["first", "second"]
    assert registry.get_submittable_spec("note") is notes


@pytest.mark.usefixtures("markdown")
def test_the_markdown_plugin_passes_the_guards(registry: PluginRegistry) -> None:
    """STORY-005 / AC-004: Schemas pass the registration guard"""
    catalog = registry.get_record_type_catalog()
    assert [(spec.name, spec.submittable) for spec in catalog] == [
        ("markdown_source", False),
        ("markdown_chunk", False),
    ]


@pytest.mark.parametrize("reliability", [-0.1, 1.1, float("nan"), "0.9", True])
def test_a_default_reliability_outside_the_range_is_refused(
    registry: PluginRegistry, reliability: Any
) -> None:
    # Given a record type with a starting score that can't be one
    note = open_record_type("note")
    note.default_reliability = reliability

    # When its plugin is registered, then the error names the record type and the field
    with pytest.raises(ValueError, match=r"'note' .*default_reliability"):
        registry.register(StandInToolProvider(record_types=[note]))

    # And nothing of the plugin stays
    _assert_nothing_is_registered(registry)


def test_two_plugins_cannot_share_one_spec_object(registry: PluginRegistry) -> None:
    # Given a plugin whose spec object is registered
    shared = open_record_type("note")
    registry.register(StandInToolProvider("first", record_types=[shared]))

    # When another plugin declares the very same object, then it is refused
    second = StandInToolProvider("second", record_types=[shared])
    with pytest.raises(ValueError, match="'first' registered: each plugin needs its"):
        registry.register(second)

    # And the record type still belongs to the first plugin
    assert registry.get_plugins_for_record_type("note") == ["first"]

    # When the first plugin is gone, then the object is free
    registry.unregister("first")
    registry.register(second)
    assert registry.get_plugins_for_record_type("note") == ["second"]
