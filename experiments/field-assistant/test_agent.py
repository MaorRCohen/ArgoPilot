"""The rules of the graph, with a scripted model and in-memory MCP servers: no AWS, no network, no cost."""

import asyncio

import pytest
from fastmcp import Client, FastMCP
from langgraph.types import Command

import agent

MINE, OTHER = "plot-mine", "plot-other"


class Farm:
    """Runs one conversation. `ran` holds the tool calls that reached the servers."""

    def __init__(self, *turns):
        self.turns, self.ran, self.specs = list(turns), [], []
        self.server = FastMCP("fake")

        @self.server.tool
        def get_plan(plot_id: str, soil_moisture: int, days: int = 7) -> dict:
            self.ran.append(("get_plan", plot_id, soil_moisture))
            return {"run_minutes": 248}

        @self.server.tool
        def list_emitters() -> dict:
            self.ran.append(("list_emitters",))
            return {"emitters": ["dripnet-pc-2.0"]}

        @self.server.tool
        def change_emitter(plot_id: str, emitter_id: str) -> dict:
            self.ran.append(("change_emitter", plot_id, emitter_id))
            return {"ok": True}

        @self.server.tool
        def delete_everything() -> dict:
            self.ran.append(("delete_everything",))
            return {"ok": True}

    def model(self, _system, messages, specs):
        self.specs, self.seen = specs, messages
        return self.turns.pop(0)

    async def plots(self):
        return [
            {"id": MINE, "name": "North block", "farm_id": agent.FARM_ID},
            {"id": OTHER, "name": "Their block", "farm_id": "someone-else"},
        ]

    def run(self, *inputs):
        """Each input is a grower message, or the answer when the graph is paused. Returns the questions asked."""

        async def go():
            asked, paused = [], False
            async with Client(self.server) as client:
                graph = await agent.build_graph([client], self.model, self.plots)
                for text in inputs:
                    message = {"messages": [{"role": "user", "content": [{"text": text}]}]}
                    config = {"configurable": {"thread_id": "1"}}
                    result = await graph.ainvoke(Command(resume=text) if paused else message, config)
                    if paused := "__interrupt__" in result:
                        asked.append(result["__interrupt__"][0].value)
            return asked

        return asyncio.run(go())

    def last_result(self):
        return self.seen[-1]["content"][0]["toolResult"]["content"][0]["json"]


def call(name, **args):
    return {"role": "assistant", "content": [{"toolUse": {"toolUseId": "t1", "name": name, "input": args}}]}


DONE = {"role": "assistant", "content": [{"text": "done"}]}


def test_model_never_sees_soil_moisture():
    farm = Farm(DONE)
    farm.run("hi")
    spec = next(s["toolSpec"] for s in farm.specs if s["toolSpec"]["name"] == "get_plan")
    schema = spec["inputSchema"]["json"]
    assert "soil_moisture" not in schema["properties"]
    assert schema["required"] == ["plot_id"]


def test_soil_moisture_comes_from_the_grower_not_the_model():
    farm = Farm(call("get_plan", plot_id=MINE, soil_moisture=9), DONE)
    asked = farm.run("how long?", "4")
    assert "North block" in asked[0]
    assert farm.ran == [("get_plan", MINE, 4)]


def test_soil_moisture_is_asked_once_per_plot_in_a_conversation():
    farm = Farm(call("get_plan", plot_id=MINE), DONE, call("get_plan", plot_id=MINE), DONE)
    assert len(farm.run("today?", "4", "and tomorrow?")) == 1
    assert farm.ran == [("get_plan", MINE, 4)] * 2


@pytest.mark.parametrize("answer", ["no idea", "11", "-1", "4.5", ""])
def test_no_plan_without_a_valid_soil_moisture(answer):
    farm = Farm(call("get_plan", plot_id=MINE), DONE)
    farm.run("how long?", answer)
    assert farm.ran == []
    assert "no soil moisture" in farm.last_result()["error"]


@pytest.mark.parametrize("name", ["get_plan", "change_emitter"])
def test_a_plot_of_another_farm_is_refused(name):
    args = {"emitter_id": "dripnet-pc-2.0"} if name == "change_emitter" else {}
    farm = Farm(call(name, plot_id=OTHER, **args), DONE)
    assert farm.run("their plot") == []  # refused without asking the grower anything
    assert farm.ran == []
    assert "not on the grower's farm" in farm.last_result()["error"]


def test_change_runs_only_after_yes():
    farm = Farm(call("change_emitter", plot_id=MINE, emitter_id="dripnet-pc-2.0"), DONE)
    asked = farm.run("we replaced them", "yes")
    assert "change_emitter" in asked[0] and "dripnet-pc-2.0" in asked[0]
    assert farm.ran == [("change_emitter", MINE, "dripnet-pc-2.0")]


def test_change_does_not_run_after_no():
    farm = Farm(call("change_emitter", plot_id=MINE, emitter_id="dripnet-pc-2.0"), DONE)
    farm.run("we replaced them", "no")
    assert farm.ran == []


def test_an_earlier_yes_does_not_cover_a_later_change():
    change = call("change_emitter", plot_id=MINE, emitter_id="dripnet-pc-2.0")
    farm = Farm(change, DONE, change, DONE)
    assert len(farm.run("replaced", "yes", "again", "no")) == 2
    assert len(farm.ran) == 1


def test_an_unknown_new_tool_needs_approval():
    farm = Farm(call("delete_everything"), DONE)
    assert len(farm.run("clean up", "no")) == 1
    assert farm.ran == []


def test_a_safe_tool_without_a_plot_runs_without_questions():
    farm = Farm(call("list_emitters"), DONE)
    assert farm.run("which emitters?") == []
    assert farm.ran == [("list_emitters",)]


def test_the_grower_does_not_see_the_models_reasoning():
    message = {"content": [{"text": "<thinking> They need\na plan. </thinking>\n\nWater 248 minutes."}]}
    assert agent.reply_text(message) == "Water 248 minutes."


def test_the_log_tells_a_refused_call_from_one_that_ran(capsys):
    change = call("change_emitter", plot_id=MINE, emitter_id="dripnet-pc-2.0")
    Farm(change, DONE, change, DONE).run("replaced", "no", "again", "yes")
    log = capsys.readouterr().out
    assert log.index("[refused] change_emitter") < log.index("[tool] change_emitter")
