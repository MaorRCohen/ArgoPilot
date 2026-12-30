from fastmcp import FastMCP
from fastmcp.server.providers.openapi import MCPType, RouteMap
from fastmcp.utilities.lifespan import combine_lifespans

from main import app as api

mcp = FastMCP.from_fastapi(
    api,
    name="agropilot-planner",
    route_maps=[
        RouteMap(tags={"agent"}, mcp_type=MCPType.TOOL),   # tagged "agent": a tool
        RouteMap(mcp_type=MCPType.EXCLUDE),                # everything else: hidden
    ],
)

app = mcp.http_app(path="/mcp")   # the MCP server, at /mcp
# A mounted app's lifespan never runs, so the planner's settings and clients would be missing: run it here too.
app.router.lifespan_context = combine_lifespans(
    app.router.lifespan_context, lambda _app: api.router.lifespan_context(api)
)
app.mount("/", api)               # every other path: the same REST API as before
