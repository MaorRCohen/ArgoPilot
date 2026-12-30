from fastmcp import FastMCP
from fastmcp.server.providers.openapi import MCPType, RouteMap

from main import app as api

mcp = FastMCP.from_fastapi(
    api,
    name="agropilot-registry",
    route_maps=[
        RouteMap(tags={"agent"}, mcp_type=MCPType.TOOL),   # tagged "agent": a tool
        RouteMap(mcp_type=MCPType.EXCLUDE),                # everything else: hidden
    ],
)

app = mcp.http_app(path="/mcp")   # the MCP server, at /mcp
app.mount("/", api)               # every other path: the same REST API as before
