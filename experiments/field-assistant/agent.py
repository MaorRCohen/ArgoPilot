"""AgroPilot field assistant: a LangGraph agent whose tools come from our MCP servers. For learning, not production."""

import asyncio
import operator
import re
from typing import Annotated, TypedDict

import boto3
import httpx
from fastmcp import Client
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

REGISTRY = "http://127.0.0.1:8000"
PLANNER = "http://127.0.0.1:8002"
FARM_ID = "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f1001"  # the grower's farm (Demo cooperative)
MODEL_ID = "amazon.nova-pro-v1:0"
REGION = "us-east-1"

SAFE = {"get_plan", "get_plot", "list_emitters"}  # any other tool needs the grower's OK
SOIL = "soil_moisture"  # filled by our code from the grower's answer, never by the model

SYSTEM_PROMPT = """You are the AgroPilot field assistant. Growers read you on a phone, in the field.
- How much to water comes only from get_plan. Never estimate or change it yourself.
- Call change_emitter only when the grower says the hardware in the field changed.
- Find an emitter's id with list_emitters. Never guess an id.
- Talk to the grower directly, as "you".
- At most 5 short lines.

The farm's plots:
{plots}"""


class State(TypedDict):
    messages: Annotated[list, operator.add]  # the conversation. New messages are appended
    plots: list  # the farm's plots, from load_farm
    approved: bool  # did the grower confirm? from approval
    soil: Annotated[dict, operator.or_]  # plot id -> soil moisture, from ask_soil. Kept for the conversation


# ============================ Tools, from MCP ============================


async def load_tools(clients):
    """Ask every MCP server for its tools: what the model sees, and which client runs each tool."""
    specs, owners, needs_soil = [], {}, set()
    for client in clients:
        for tool in await client.list_tools():
            # Amazon Nova accepts only these three keys at the top level of a schema.
            schema = {k: v for k, v in tool.input_schema.items() if k in ("type", "properties", "required")}
            if SOIL in schema.get("properties", {}):
                needs_soil.add(tool.name)
                schema["properties"] = {k: v for k, v in schema["properties"].items() if k != SOIL}
                schema["required"] = [name for name in schema.get("required", []) if name != SOIL]
            specs.append(
                {"toolSpec": {"name": tool.name, "description": tool.description, "inputSchema": {"json": schema}}}
            )
            owners[tool.name] = client
    return specs, owners, needs_soil


async def call_mcp(client, name, args):
    result = await client.call_tool(name, args, raise_on_error=False)
    if result.is_error:
        return {"error": result.content[0].text}
    return result.structured_content


def tool_calls(message):
    return [block["toolUse"] for block in message["content"] if "toolUse" in block]


# ============================ Graph ============================


async def build_graph(clients, converse, fetch_plots):
    specs, owners, needs_soil = await load_tools(clients)

    def off_farm(state, call):
        return "plot_id" in call["input"] and call["input"]["plot_id"] not in [p["id"] for p in state["plots"]]

    def missing_soil(state):
        """Plots of this farm that need a soil moisture we did not hear yet, each once."""
        calls = tool_calls(state["messages"][-1])
        plots = [c["input"].get("plot_id") for c in calls if c["name"] in needs_soil and not off_farm(state, c)]
        return [p for p in dict.fromkeys(plots) if p and state.get("soil", {}).get(p) is None]

    def risky(state):
        """Calls that need the grower's OK. A plot of another farm is refused in tools, so we do not ask about it."""
        return [c for c in tool_calls(state["messages"][-1]) if c["name"] not in SAFE and not off_farm(state, c)]

    async def load_farm(state: State):
        return {"plots": [p for p in await fetch_plots() if p["farm_id"] == FARM_ID]}

    async def agent(state: State):
        system = SYSTEM_PROMPT.format(plots=state["plots"])
        return {"messages": [await asyncio.to_thread(converse, system, state["messages"], specs)]}

    async def ask_soil(state: State):
        names = {p["id"]: p["name"] for p in state["plots"]}
        soil = {}
        for plot_id in missing_soil(state):
            answer = interrupt(f"How wet is the soil on {names[plot_id]} now? 0 = completely dry, 10 = full")
            text = str(answer).strip()
            soil[plot_id] = int(text) if text in map(str, range(11)) else None
        return {"soil": soil}

    async def approval(state: State):
        answer = interrupt(f"Confirm (yes/no): {[{c['name']: c['input']} for c in risky(state)]}")
        return {"approved": str(answer).strip().lower() == "yes"}

    async def tools(state: State):
        results = []
        for call in tool_calls(state["messages"][-1]):
            name, args = call["name"], {k: v for k, v in call["input"].items() if k != SOIL}
            soil = state.get("soil", {}).get(args.get("plot_id"))
            ran = False
            if name not in owners:
                output = {"error": "There is no such tool."}
            elif off_farm(state, call):
                output = {"error": "This plot is not on the grower's farm."}
            elif name not in SAFE and not state.get("approved"):
                output = {"error": "The grower did not confirm. Do not try again."}
            elif name in needs_soil and soil is None:
                output = {"error": "The grower gave no soil moisture from 0 to 10. There is no plan without it."}
            else:
                ran = True
                output = await call_mcp(owners[name], name, args | ({SOIL: soil} if name in needs_soil else {}))
            print(f"  [{'tool' if ran else 'refused'}] {name} {args}")
            results.append({"toolResult": {"toolUseId": call["toolUseId"], "content": [{"json": output}]}})
        return {"messages": [{"role": "user", "content": results}]}

    def after_soil(state: State):
        return "approval" if risky(state) else "tools"

    def after_agent(state: State):
        if not tool_calls(state["messages"][-1]):
            return END
        return "ask_soil" if missing_soil(state) else after_soil(state)

    builder = StateGraph(State)
    for node in (load_farm, agent, ask_soil, approval, tools):
        builder.add_node(node.__name__, node)
    builder.add_edge(START, "load_farm")
    builder.add_edge("load_farm", "agent")
    builder.add_conditional_edges("agent", after_agent, ["ask_soil", "approval", "tools", END])
    builder.add_conditional_edges("ask_soil", after_soil, ["approval", "tools"])
    builder.add_edge("approval", "tools")
    builder.add_edge("tools", "agent")
    return builder.compile(checkpointer=InMemorySaver())


# ============================ Chat ============================


def reply_text(message):
    """What the grower reads: Nova may put its reasoning in <thinking> tags, which is not for them."""
    text = " ".join(block["text"] for block in message["content"] if "text" in block)
    return re.sub(r"<thinking>.*?</thinking>", "", text, flags=re.DOTALL).strip()


def bedrock_converse():
    bedrock = boto3.client("bedrock-runtime", region_name=REGION)

    def converse(system, messages, specs):
        response = bedrock.converse(
            modelId=MODEL_ID, system=[{"text": system}], messages=messages, toolConfig={"tools": specs}
        )
        return response["output"]["message"]

    return converse


async def fetch_plots():
    async with httpx.AsyncClient() as http:
        return (await http.get(f"{REGISTRY}/v1/plots")).raise_for_status().json()


async def main():
    async with Client(f"{REGISTRY}/mcp") as registry, Client(f"{PLANNER}/mcp") as planner:
        graph = await build_graph([registry, planner], bedrock_converse(), fetch_plots)
        thread = 1
        while (text := await asyncio.to_thread(input, "grower> ")) != "exit":
            if text == "new":  # start a new conversation
                thread += 1
                continue
            config = {"configurable": {"thread_id": str(thread)}}
            result = await graph.ainvoke({"messages": [{"role": "user", "content": [{"text": text}]}]}, config)
            while "__interrupt__" in result:  # the graph is paused, waiting for the grower
                answer = await asyncio.to_thread(input, f"{result['__interrupt__'][0].value}\nanswer> ")
                result = await graph.ainvoke(Command(resume=answer), config)
            print("agent>", reply_text(result["messages"][-1]))


if __name__ == "__main__":
    asyncio.run(main())
