import asyncio

from fastapi.testclient import TestClient
from fastmcp import Client

import config
import mcp_server


def test_only_get_plan_is_a_tool():
    async def tool_names() -> set[str]:
        async with Client(mcp_server.mcp) as client:
            return {tool.name for tool in await client.list_tools()}

    assert asyncio.run(tool_names()) == {"get_plan"}


def test_plan_through_the_mounted_app_answers_503_when_upstreams_are_down(monkeypatch):
    # Nothing listens on port 1: the planner must answer 503, not 500.
    monkeypatch.setenv("REGISTRY_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("WEATHER_URL", "http://127.0.0.1:1")
    # get_settings() caches the first load; reset it so these variables are read.
    monkeypatch.setattr(config, "_settings", None)
    with TestClient(mcp_server.app) as client:
        response = client.get("/v1/plots/x/plan", params={"soil_moisture": 5})
    assert response.status_code == 503
