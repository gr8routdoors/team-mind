"""The MCP server: it lists the plugins' tools, and passes each call on."""

from mcp.server import Server
from mcp.types import TextContent, Tool

from team_mind_mcp.json_types import JsonObject
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.tool_arguments import check_arguments


class MCPGateway:
    """The core MCP server that routes requests to the PluginRegistry."""

    def __init__(self, name: str = "team-mind-mcp"):
        self.server = Server(name)
        self.registry = PluginRegistry()
        self._setup_handlers()

    def _setup_handlers(self) -> None:
        @self.server.list_tools()
        async def handle_list_tools() -> list[Tool]:
            return self.registry.get_all_tools()

        # The library's own check would refuse a whole list over one bad item.
        @self.server.call_tool(validate_input=False)
        async def handle_call_tool(
            name: str, arguments: JsonObject | None
        ) -> list[TextContent]:
            plugin = self.registry.get_plugin_for_tool(name)
            if not plugin:
                raise ValueError(f"Unknown tool: {name}")

            args = arguments or {}
            check_arguments(plugin, name, args)
            return await plugin.call_tool(name, args)
