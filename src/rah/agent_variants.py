"""Harness policies and LangGraph orchestration over adapters supplied by Harness."""

from typing import TypedDict

HARNESS_NAMES = ("rah-baseline", "rah-structured", "langgraph-react")
BASELINE = HARNESS_NAMES[0]
STRUCTURED = HARNESS_NAMES[1]
LANGGRAPH = HARNESS_NAMES[2]
OBSERVATION_LIMIT = 6000
REPAIR_LIMIT = 2
STEP_LIMIT = 40


def compact(observation):
    def shorten(value):
        half = OBSERVATION_LIMIT // 2
        if not isinstance(value, str) or len(value) <= OBSERVATION_LIMIT:
            return value
        return f"{value[:half]}\n[omitted {len(value) - OBSERVATION_LIMIT} characters]\n{value[-half:]}"

    return {key: shorten(value) if key in {"stdout", "stderr", "content"} else value
            for key, value in observation.items()}


def validate_tool_args(tool, args):
    required = {"list": (), "read": ("path",), "write": ("path", "content"), "exec": ("command",)}
    for field in required[tool]:
        if not isinstance(args.get(field), str) or (field != "content" and not args[field]):
            raise ValueError(f"{field} must be a {'nonempty ' if field != 'content' else ''}string")


class Routing(TypedDict):
    route: str


def run_langgraph(ask, dispatch):
    from langgraph.graph import END, START, StateGraph

    graph = StateGraph(Routing)
    graph.add_node("model", lambda state: {"route": ask()})
    graph.add_node("tool", lambda state: {"route": dispatch()})
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", lambda state: state["route"],
                                {"tool": "tool", "model": "model", "stop": END})
    graph.add_conditional_edges("tool", lambda state: state["route"], {"model": "model", "stop": END})
    graph.compile().invoke({"route": "model"}, {"recursion_limit": 2 * STEP_LIMIT + 4})
