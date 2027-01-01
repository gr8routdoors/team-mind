"""Which arguments a tool takes, and whether a call's arguments fit."""

from jsonschema.exceptions import ValidationError, best_match
from jsonschema.validators import validator_for

from team_mind_mcp.json_types import JsonObject, JsonSchema
from team_mind_mcp.plugins import ToolProvider

_NAMES_OPTIONS_ELSEWHERE = {
    "$ref",
    "allOf",
    "anyOf",
    "dependentSchemas",
    "if",
    "oneOf",
    "unevaluatedProperties",
}


def closed(schema: JsonSchema) -> JsonSchema:
    """The schema, but refusing options that it doesn't name.

    A misspelled option would otherwise be ignored, and the caller would take the
    answer for what it asked for. A tool that does take any option says so itself,
    with ``additionalProperties``. A schema that may name options outside its
    ``properties`` stays as it is, since closing it would refuse those too.
    """
    if "properties" not in schema or _NAMES_OPTIONS_ELSEWHERE & schema.keys():
        return schema
    return {"additionalProperties": False, **schema}


def check_arguments(
    plugin: ToolProvider, tool_name: str, arguments: JsonObject
) -> None:
    """Check a call against the tool's schema, but for items the plugin judges.

    Raises:
        ValueError: The arguments don't fit.
    """
    schemas = {tool.name: tool.inputSchema for tool in plugin.get_tools()}
    schema = closed(schemas.get(tool_name, {}))
    judged_by_item = plugin.lists_judged_by_item.get(tool_name, set())
    validator = validator_for(schema)
    validator.check_schema(schema)

    def is_in_an_item(error: ValidationError) -> bool:
        path = error.absolute_path
        return len(path) > 1 and path[0] in judged_by_item

    refusal = best_match(
        error
        for error in validator(schema).iter_errors(arguments)
        if not is_in_an_item(error)
    )
    if refusal is not None:
        raise ValueError(f"Input validation error: {refusal.message}")
