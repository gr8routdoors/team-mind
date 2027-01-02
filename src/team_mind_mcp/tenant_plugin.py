"""The tools that add and list tenants."""

import json
from dataclasses import asdict

from mcp.types import TextContent, Tool

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.storage import Storage


class TenantPlugin(ToolProvider):
    """Exposes tenant management as MCP tools."""

    def __init__(self, storage: Storage):
        self.storage = storage

    @property
    def name(self) -> str:
        return "tenant_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="register_tenant",
                description="Register a new tenant for data isolation.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "tenant_id": {
                            "type": "string",
                            "description": (
                                "Unique identifier for the tenant. It becomes a "
                                "folder name, so it can't hold a slash or a colon."
                            ),
                        },
                    },
                    "required": ["tenant_id"],
                },
            ),
            Tool(
                name="list_tenants",
                description="List all registered tenants.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            ),
        ]

    async def call_tool(self, name: str, arguments: JsonObject) -> list[TextContent]:
        if name == "register_tenant":
            tenant_id: str | None = arguments.get("tenant_id")
            if not tenant_id:
                raise ValueError("tenant_id is required")
            await self.storage.create_tenant(tenant_id)
            result = {"status": "registered", "tenant_id": tenant_id}
            return [TextContent(type="text", text=json.dumps(result))]

        if name == "list_tenants":
            tenants = [asdict(tenant) for tenant in await self.storage.list_tenants()]
            return [TextContent(type="text", text=json.dumps(tenants))]

        raise ValueError(f"Unsupported tool: {name}")
