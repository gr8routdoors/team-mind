"""Calling a plugin's tools the way the gateway does."""

import json
from typing import Any

from team_mind_mcp.plugins import ToolProvider


async def ask_for_text(plugin: ToolProvider, tool: str, /, **arguments: Any) -> str:
    """Call a tool, and return the text of its one reply."""
    [reply] = await plugin.call_tool(tool, arguments)
    return reply.text


async def ask(plugin: ToolProvider, tool: str, /, **arguments: Any) -> Any:
    """Call a tool that replies in JSON, and return what it says."""
    return json.loads(await ask_for_text(plugin, tool, **arguments))
