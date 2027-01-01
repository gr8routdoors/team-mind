"""
SPEC-010 / STORY-007: TenantPlugin MCP tools (register_tenant, list_tenants)
"""

import pytest
from tool_calls import ask

from team_mind_mcp.server import PluginRegistry
from team_mind_mcp.tenant_manager import TenantStorageManager
from team_mind_mcp.tenant_plugin import TenantPlugin


@pytest.fixture
def plugin(tenants: TenantStorageManager) -> TenantPlugin:
    return TenantPlugin(tenants)


def test_the_tenant_tools_are_offered(
    registry: PluginRegistry, plugin: TenantPlugin
) -> None:
    # Given a registry with the plugin
    registry.register(plugin)

    # When its tools are listed, then both are there
    tools = [tool.name for tool in registry.get_all_tools()]
    assert tools == ["register_tenant", "list_tenants"]


@pytest.mark.asyncio
async def test_every_tenant_is_listed(
    plugin: TenantPlugin, tenants: TenantStorageManager
) -> None:
    # Given a new Team Mind, which only has the default tenant
    [default] = await ask(plugin, "list_tenants")
    assert default["tenant_id"] == "default"

    # When another tenant is registered
    await ask(plugin, "register_tenant", tenant_id="acme")

    # Then it is listed too, with all that is known of it
    listed = await ask(plugin, "list_tenants")
    assert [tenant["tenant_id"] for tenant in listed] == ["default", "acme"]
    assert listed == tenants.list_tenants()


@pytest.mark.asyncio
async def test_a_tenant_can_be_registered_again(
    plugin: TenantPlugin, tenants: TenantStorageManager
) -> None:
    # Given a registered tenant
    first = await ask(plugin, "register_tenant", tenant_id="acme")
    before = tenants.list_tenants()

    # When it is registered again, then the answer is the same and nothing changes
    again = await ask(plugin, "register_tenant", tenant_id="acme")
    assert first == again == {"status": "registered", "tenant_id": "acme"}
    assert tenants.list_tenants() == before
