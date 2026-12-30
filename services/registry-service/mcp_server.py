from fastmcp import FastMCP

from main import app as api

mcp = FastMCP.from_fastapi(api, name="agropilot-registry")

app = mcp.http_app(path="/mcp")   # the MCP server, at /mcp
app.mount("/", api)               # every other path: the same REST API as before
