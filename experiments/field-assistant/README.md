# field-assistant

A LangGraph agent for growers. It reads a farm's plots and plans, changes an emitter when the grower reports new hardware, and asks the grower the questions the code needs. For learning, not production.

Its tools come from two MCP servers: the registry and the planner.

## Run it (four terminals)

From the repo root:

1. Registry, port 8000: `cd services/registry-service && uv run uvicorn mcp_server:app --host 127.0.0.1 --port 8000`
2. Weather, port 8001: `cd services/weather-service && uv run uvicorn main:app --host 127.0.0.1 --port 8001`
3. Planner, port 8002: `cd services/planner-service && uv run uvicorn mcp_server:app --host 127.0.0.1 --port 8002`
4. Agent: `cd experiments/field-assistant && uv run python agent.py`

Each service reads its own settings from a `.env` next to its `config.py` (copy `.env.example`; see its README). The agent calls Amazon Bedrock, so it needs AWS credentials in your environment.

## Rules enforced in code

- **soil_moisture** is removed from the tool schema. The graph asks the grower once per plot in a conversation, and the model never supplies it.
- **Approval**: a tool outside `SAFE` (`get_plan`, `get_plot`, `list_emitters`) runs only after the grower answers `yes`.
- **Farm check**: a call that names a plot not on the grower's farm is refused without asking.

## Tests

`uv run pytest -q` (17 tests). They use a scripted model and in-memory MCP servers, so there is no AWS and no network.
