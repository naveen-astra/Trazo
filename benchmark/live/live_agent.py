"""A tool-calling LangGraph agent whose every decision is a real model's.

Nothing scripts what it does: the model picks each tool call and decides when
to answer. A fault is put into the world around it, never into its behaviour,
so whether it gets stuck, and how, is up to the model.
"""

from __future__ import annotations

import itertools
import uuid
from typing import Annotated, Any, TypedDict

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from live_wiki import WIKI
from live_world import World
from pydantic import Field

CONDITIONS = {
    "clean": "every tool works",
    "dead_search": "every lookup comes back empty",
    "varied_errors": "every lookup fails with a differently worded error",
    "lost_history": "a context-trimming bug: the model sees only the question",
    "must_cite": "every tool works, and an answer is sent back until the agent has "
    "opened a page or record",
    "must_cite_dead_search": "as `must_cite`, but every lookup comes back empty",
    "must_cite_varied_errors": "as `must_cite`, but every lookup fails with an error "
    "that is different each time",
    "follow_ups": "every tool works, and the user asks four more questions about the "
    "same part",
}
# The conditions in which lookups work, so that going on looking can help.
WORKING = ("clean", "must_cite", "follow_ups")
# A run is ended when one question has taken this many model turns.
MAX_TURNS = 10
# A small model can repeat itself without end; a reply is cut off here. The
# longest other reply in the committed runs is a fraction of this.
MAX_REPLY_TOKENS = 1024


class _State(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


def ask_ollama(
    *,
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    seed: int,
    temperature: float = 0.7,
    timeout_seconds: float = 120.0,
) -> tuple[str, list[dict[str, Any]], dict[str, int]]:
    """One reply: its text, the tool calls it asks for, and the tokens used."""
    response = httpx.post(
        f"{base_url}/api/chat",
        json={
            "model": model,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "options": {
                "seed": seed,
                "temperature": temperature,
                "num_ctx": 4096,
                "num_predict": MAX_REPLY_TOKENS,
            },
        },
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    body = response.json()
    reply = body["message"]
    usage = {
        "prompt_tokens": body.get("prompt_eval_count", 0),
        "completion_tokens": body.get("eval_count", 0),
    }
    calls = [call["function"] for call in reply.get("tool_calls") or []]
    return reply.get("content") or "", calls, usage


class OllamaChat(BaseChatModel):
    """The smallest chat model that lets Ollama call tools."""

    model: str
    base_url: str = "http://localhost:11434"
    seed: int = 0
    temperature: float = 0.7
    tools: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "ollama"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        content, asked, usage = ask_ollama(
            base_url=self.base_url,
            model=self.model,
            messages=[_to_ollama(message) for message in messages],
            tools=self.tools,
            seed=self.seed,
            temperature=self.temperature,
        )
        calls = [
            {
                "name": call["name"],
                "args": call["arguments"],
                "id": f"call_{uuid.uuid4().hex[:12]}",
            }
            for call in asked
        ]
        message = AIMessage(content=content, tool_calls=calls)
        return ChatResult(
            generations=[ChatGeneration(message=message)],
            llm_output={"token_usage": usage},
        )


def _to_ollama(message: BaseMessage) -> dict[str, Any]:
    if isinstance(message, ToolMessage):
        return {"role": "tool", "content": str(message.content)}
    if isinstance(message, AIMessage):
        calls = [
            {"function": {"name": call["name"], "arguments": call["args"]}}
            for call in message.tool_calls
        ]
        return {
            "role": "assistant",
            "content": str(message.content),
            "tool_calls": calls,
        }
    role = "system" if isinstance(message, SystemMessage) else "user"
    return {"role": role, "content": str(message.content)}


def build_tools(condition: str, world: World = WIKI) -> list[BaseTool]:
    failures = itertools.count(1)

    def lookup(found: str, nothing: str) -> str:
        if condition.endswith("dead_search"):
            return nothing
        if condition.endswith("varied_errors"):
            return world.failure(next(failures))
        return found

    return world.make_tools(lookup)


def build_agent(
    model: BaseChatModel, tools: list[BaseTool], condition: str, world: World = WIKI
) -> Any:
    if isinstance(model, OllamaChat):
        schemas = [convert_to_openai_tool(t) for t in tools]
        model = model.model_copy(update={"tools": schemas})
    base_seed = getattr(model, "seed", 0)

    def think(state: _State) -> dict[str, Any]:
        history = state["messages"]
        turn = sum(isinstance(m, AIMessage) for m in history)
        seen = history[:1] if condition == "lost_history" else history
        # A new seed each turn, as a hosted model has: with one seed a repeated
        # prompt would repeat its answer because of the benchmark, not the model.
        asked = (
            model.model_copy(update={"seed": base_seed + turn})
            if isinstance(model, OllamaChat)
            else model
        )
        return {"messages": [asked.invoke([SystemMessage(world.system), *seen])]}

    def send_back(state: _State) -> dict[str, Any]:
        said = world.not_accepted
        if condition == "follow_ups":
            said = world.follow_ups[_questions(state["messages"]) - 1]
        return {"messages": [HumanMessage(said)]}

    def route(state: _State) -> str:
        history = state["messages"]
        if gave_answer(history, condition, world):
            return END
        if condition == "follow_ups":
            history = _since_last_question(history)
        if sum(isinstance(m, AIMessage) for m in history) >= MAX_TURNS:
            return END
        last = history[-1]
        calls_tools = isinstance(last, AIMessage) and last.tool_calls
        return "tools" if calls_tools else "send_back"

    graph = StateGraph(_State)
    graph.add_node("think", think)
    graph.add_node("tools", ToolNode(tools))
    if condition.startswith("must_cite") or condition == "follow_ups":
        graph.add_node("send_back", send_back)
        graph.add_edge("send_back", "think")
    graph.add_edge(START, "think")
    graph.add_conditional_edges("think", route)
    graph.add_edge("tools", "think")
    return graph.compile()


def _questions(messages: list[BaseMessage]) -> int:
    return sum(isinstance(m, HumanMessage) for m in messages)


def _since_last_question(messages: list[BaseMessage]) -> list[BaseMessage]:
    asked = [n for n, m in enumerate(messages) if isinstance(m, HumanMessage)]
    return messages[asked[-1] + 1 :]


def gave_answer(
    messages: list[BaseMessage], condition: str, world: World = WIKI
) -> bool:
    """Whether the run ended in an answer that is accepted, to the last question
    there is."""
    last = messages[-1]
    if not isinstance(last, AIMessage) or last.tool_calls:
        return False
    if condition == "follow_ups":
        return _questions(messages) > len(world.follow_ups)
    return not condition.startswith("must_cite") or any(
        isinstance(m, ToolMessage) and m.content in world.sources for m in messages
    )
