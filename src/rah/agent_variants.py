"""Harness policies and LangGraph orchestration over adapters supplied by Harness."""

from collections.abc import Callable
from functools import cache
from threading import Lock
from typing import TypedDict

HARNESS_NAMES = ("rah-baseline", "rah-structured", "langgraph-react")
BASELINE = HARNESS_NAMES[0]
STRUCTURED = HARNESS_NAMES[1]
LANGGRAPH = HARNESS_NAMES[2]
OBSERVATION_LIMIT = 6000
REPAIR_LIMIT = 2
STEP_LIMIT = 40
_graph_lock = Lock()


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


class RunCallbacks(TypedDict):
    ask: Callable[[], str]
    dispatch: Callable[[], str]


@cache
def _compiled_graph():
    from langgraph.graph import END, START, StateGraph
    from langgraph.runtime import Runtime

    def model(state: Routing, runtime: Runtime[RunCallbacks]):
        return {"route": runtime.context["ask"]()}

    def tool(state: Routing, runtime: Runtime[RunCallbacks]):
        return {"route": runtime.context["dispatch"]()}

    graph = StateGraph(Routing, context_schema=RunCallbacks)
    graph.add_node("model", model)
    graph.add_node("tool", tool)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", lambda state: state["route"],
                                {"tool": "tool", "model": "model", "stop": END})
    graph.add_conditional_edges("tool", lambda state: state["route"], {"model": "model", "stop": END})
    return graph.compile()


def run_langgraph(ask, dispatch):
    # Serialize the first cache miss, while invocations use independent contexts.
    with _graph_lock:
        graph = _compiled_graph()
    graph.invoke(
        {"route": "model"},
        {"recursion_limit": 2 * STEP_LIMIT + 4},
        context={"ask": ask, "dispatch": dispatch},
    )
