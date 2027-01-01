"""
SPEC-001 / STORY-001: MCP Gateway & Plugin Registry
"""

import json
from collections.abc import Mapping, Set
from typing import Any, ClassVar, cast

import pytest
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ListToolsRequest,
    ListToolsResult,
    TextContent,
    Tool,
)
from stand_ins import StandInToolProvider

from team_mind_mcp.server import MCPGateway, ToolProvider


def gateway_with(plugin: ToolProvider) -> MCPGateway:
    """A gateway that serves the tools of one plugin."""
    gateway = MCPGateway()
    gateway.registry.register(plugin)
    return gateway


async def list_tools(gateway: MCPGateway) -> list[Tool]:
    """Ask for the tools, as a client would."""
    reply = await gateway.server.request_handlers[ListToolsRequest](
        ListToolsRequest(method="tools/list")
    )
    return cast(ListToolsResult, reply.root).tools


async def call(
    gateway: MCPGateway, tool: str, arguments: dict[str, Any] | None = None
) -> tuple[bool, str]:
    """Call a tool, as a client would: whether that is an error, and the text."""
    params = CallToolRequestParams(name=tool, arguments=arguments)
    reply = await gateway.server.request_handlers[CallToolRequest](
        CallToolRequest(method="tools/call", params=params)
    )
    result = cast(CallToolResult, reply.root)
    [content] = result.content
    return bool(result.isError), cast(TextContent, content).text


def test_the_server_introduces_itself_by_name() -> None:
    """
    AC-001: Server Initialized
    """
    # Given a gateway with default settings
    # When a client connects, then this is what the server answers with
    options = MCPGateway().server.create_initialization_options()
    assert options.server_name == "team-mind-mcp"
    assert options.server_version
    assert options.capabilities.tools is not None


@pytest.mark.asyncio
async def test_a_plugins_tools_are_offered() -> None:
    """
    AC-002: Plugin Registration
    """
    # Given a plugin with a tool
    plugin = StandInToolProvider(tools=["test_tool"])

    # When a client asks for the tools of a gateway with that plugin
    [tool] = await list_tools(gateway_with(plugin))

    # Then the tool is there as declared, and says that it takes no other options
    assert tool.name == "test_tool"
    assert tool.description == "For a test."
    assert tool.inputSchema == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }


@pytest.mark.asyncio
async def test_a_tool_that_is_not_there_is_an_error() -> None:
    """
    AC-003: Rejects Unregistered Tools
    """
    # Given a gateway with one tool
    gateway = gateway_with(StandInToolProvider(tools=["test_tool"]))

    # When another is called, then the reply says that it doesn't exist
    assert await call(gateway, "unknown_tool") == (True, "Unknown tool: unknown_tool")

    # And the gateway still serves the one that it has
    assert await call(gateway, "test_tool") == (False, "ok")


class EchoingPlugin(StandInToolProvider):
    """Has two tools with the same options, and answers with those it was given.

    One of them judges the items of the list ``numbers`` by itself.
    """

    lists_judged_by_item: ClassVar[Mapping[str, Set[str]]] = {"judging": {"numbers"}}

    def __init__(self, schema: dict[str, Any]) -> None:
        super().__init__("echoing", tools=["judging", "checked"])
        self._schema = schema

    def get_tools(self) -> list[Tool]:
        return [
            Tool(name=tool, description="For a test.", inputSchema=self._schema)
            for tool in self._tools
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> list[TextContent]:
        del name
        return [TextContent(type="text", text=json.dumps(arguments))]


NUMBERS = {"type": "array", "items": {"type": "number"}}
TWO_LISTS = {
    "type": "object",
    "properties": {"numbers": NUMBERS, "others": NUMBERS},
    "required": ["numbers"],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments", "reason"),
    [
        ("judging", {}, "'numbers' is a required property"),
        ("judging", {"numbers": "1"}, "'1' is not of type 'array'"),
        ("judging", {"numbers": [], "others": ["a"]}, "'a' is not of type 'number'"),
        ("checked", {"numbers": [1, "a"]}, "'a' is not of type 'number'"),
        (
            "checked",
            {"numbers": [], "nmbers": [1]},
            "Additional properties are not allowed ('nmbers' was unexpected)",
        ),
    ],
)
async def test_a_call_that_does_not_fit_the_schema_is_refused(
    tool: str, arguments: dict[str, Any], reason: str
) -> None:
    # Given a tool with a schema
    gateway = gateway_with(EchoingPlugin(TWO_LISTS))

    # When a call doesn't fit it, then the plugin isn't called, and the reply says why
    reply = await call(gateway, tool, arguments)
    assert reply == (True, f"Input validation error: {reason}")


@pytest.mark.asyncio
async def test_a_tool_can_judge_the_items_of_a_list_by_itself() -> None:
    # Given a tool that answers for each item of a list
    gateway = gateway_with(EchoingPlugin(TWO_LISTS))

    # When an item doesn't fit the schema, then the tool receives the whole list
    reply = await call(gateway, "judging", {"numbers": [1, "a"]})
    assert reply == (False, '{"numbers": [1, "a"]}')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schema",
    [
        pytest.param({"type": "object"}, id="lists no options"),
        pytest.param(
            {"type": "object", "properties": {}, "additionalProperties": True},
            id="takes any other",
        ),
        pytest.param(
            {
                "properties": {},
                "oneOf": [{"properties": {"color": {"type": "string"}}}],
            },
            id="names it elsewhere",
        ),
        pytest.param(
            {"properties": {}, "unevaluatedProperties": True}, id="takes any left over"
        ),
    ],
)
async def test_a_tool_can_take_options_that_it_does_not_name(
    schema: dict[str, Any],
) -> None:
    # Given a tool whose schema allows for more than the options that it lists
    gateway = gateway_with(EchoingPlugin(schema))

    # When it is called with one of those, then it receives it
    reply = await call(gateway, "checked", {"color": "red"})
    assert reply == (False, '{"color": "red"}')
