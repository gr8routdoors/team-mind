"""The tool that tells which record types there are."""

import json

from mcp.types import TextContent, Tool

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.registry import PluginRegistry


class RecordTypeDiscoveryPlugin(ToolProvider):
    """Exposes the record type catalog as an MCP tool for AI client discovery."""

    def __init__(self, registry: PluginRegistry):
        self.registry = registry

    @property
    def name(self) -> str:
        return "discovery_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="list_record_types",
                description=(
                    "Discover available record types and their schemas across all "
                    "plugins."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "plugins": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Filter to record types from these plugins only."
                            ),
                        },
                        "record_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Filter to these record type names only.",
                        },
                    },
                },
            )
        ]

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        if name != "list_record_types":
            raise ValueError(f"Unsupported tool: {name}")

        plugins: list[str] | None = arguments.get("plugins")
        record_types: list[str] | None = arguments.get("record_types")
        found = [
            {
                "plugin": spec.plugin,
                "name": spec.name,
                "description": spec.description,
                "schema": spec.schema,
                "submittable": spec.submittable,
            }
            for spec in self.registry.get_record_type_catalog()
            if (plugins is None or spec.plugin in plugins)
            and (record_types is None or spec.name in record_types)
        ]
        return [TextContent(type="text", text=json.dumps(found, indent=2))]
