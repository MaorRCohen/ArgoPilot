import asyncio

from fastmcp import Client

import mcp_server


def test_only_agent_tagged_endpoints_are_tools():
    async def tool_names() -> set[str]:
        async with Client(mcp_server.mcp) as client:
            return {tool.name for tool in await client.list_tools()}

    assert asyncio.run(tool_names()) == {"get_plot", "list_emitters", "change_emitter"}
