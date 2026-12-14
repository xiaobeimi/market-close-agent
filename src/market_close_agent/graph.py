from collections.abc import Callable
from datetime import date, datetime
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from .service import MarketService


class State(TypedDict, total=False):
    task: Literal["daily", "morning", "huijin", "buffett", "volume"]
    now: datetime
    day: date
    watchlist: list[str]
    refresh: bool
    symbol: str | None
    days: int
    result: dict[str, Any]
    interpretation: str


def build_graph(
    service: MarketService, interpret: Callable[[dict[str, Any]], str] | None = None
):
    def daily(state: State) -> State:
        return {
            "result": service.daily(
                state["day"],
                state["now"],
                state["watchlist"],
                state["refresh"],
            )
        }

    def volume(state: State) -> State:
        points = service.volume(
            state["symbol"], state.get("day"), state["days"], state["now"]
        )
        return {"result": {"symbol": state["symbol"], "points": points}}

    def morning(state: State) -> State:
        return {"result": service.morning(state["now"])}

    def huijin(state: State) -> State:
        return {"result": service.huijin(state["now"])}

    def buffett(state: State) -> State:
        return {"result": service.buffett(state["now"])}

    graph = StateGraph(State)
    graph.add_node("daily", daily)
    graph.add_node("morning", morning)
    graph.add_node("huijin", huijin)
    graph.add_node("buffett", buffett)
    graph.add_node("volume", volume)
    graph.add_conditional_edges(
        START,
        lambda state: state["task"],
        {
            "daily": "daily",
            "morning": "morning",
            "huijin": "huijin",
            "buffett": "buffett",
            "volume": "volume",
        },
    )
    destination = END
    if interpret is not None:
        graph.add_node(
            "interpret", lambda state: {"interpretation": interpret(state["result"])}
        )
        graph.add_edge("interpret", END)
        destination = "interpret"
    graph.add_edge("daily", destination)
    graph.add_edge("morning", destination)
    graph.add_edge("huijin", destination)
    graph.add_edge("buffett", destination)
    graph.add_edge("volume", destination)
    return graph.compile()
