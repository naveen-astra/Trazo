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
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from live_wiki import read, search
from pydantic import Field

CONDITIONS = {
    "clean": "every tool works",
    "dead_search": 'every lookup returns "No results found."',
    "varied_errors": "every lookup fails with a differently worded error",
    "lost_history": "a context-trimming bug: the model sees only the question",
}
# A run still calling tools after this many model turns is ended.
MAX_TURNS = 10
LOOKUPS = ("search_wiki", "read_page")

_SYSTEM = (
    "You answer questions about the company from its wiki. Look things up with the "
    "tools; never guess. Search results are cut short, so read the page. If a lookup "
    "does not help, try another before giving up. When you know the answer, reply "
    "with one short sentence and no tool call."
)


class _State(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


class OllamaChat(BaseChatModel):
    """The smallest chat model that lets Ollama call tools."""

    model: str
    base_url: str = "http://localhost:11434"
    seed: int = 0
    temperature: float = 0.7
    tools: list[dict[str, Any]] = Field(default_factory=list)
    timeout_seconds: float = 120.0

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
        response = httpx.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": [_to_ollama(message) for message in messages],
                "tools": self.tools,
                "stream": False,
                "options": {
                    "seed": self.seed,
                    "temperature": self.temperature,
                    "num_ctx": 4096,
                },
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        body = response.json()
        reply = body["message"]
        calls = [
            {
                "name": call["function"]["name"],
                "args": call["function"]["arguments"],
                "id": f"call_{uuid.uuid4().hex[:12]}",
            }
            for call in reply.get("tool_calls") or []
        ]
        message = AIMessage(content=reply.get("content") or "", tool_calls=calls)
        usage = {
            "prompt_tokens": body.get("prompt_eval_count", 0),
            "completion_tokens": body.get("eval_count", 0),
        }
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


def build_tools(condition: str) -> list[BaseTool]:
    failures = itertools.count(1)

    def lookup(answer: str) -> str:
        if condition == "dead_search":
            return "No results found."
        if condition == "varied_errors":
            n = next(failures)
            return f"Error: upstream timed out after {900 + 137 * n} ms (request {n})"
        return answer

    @tool
    def search_wiki(query: str) -> str:
        """Search the company wiki. Returns the titles of matching pages and the
        start of each."""
        return lookup(search(query))

    @tool
    def read_page(title: str) -> str:
        """Read one wiki page in full, by its exact title."""
        return lookup(read(title))

    @tool
    def add(a: float, b: float) -> float:
        """Add two numbers."""
        return a + b

    @tool
    def multiply(a: float, b: float) -> float:
        """Multiply two numbers."""
        return a * b

    return [search_wiki, read_page, add, multiply]


def build_agent(model: BaseChatModel, tools: list[BaseTool], condition: str) -> Any:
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
        return {"messages": [asked.invoke([SystemMessage(_SYSTEM), *seen])]}

    def route(state: _State) -> str:
        turns = sum(isinstance(m, AIMessage) for m in state["messages"])
        return END if gave_answer(state["messages"]) or turns >= MAX_TURNS else "tools"

    graph = StateGraph(_State)
    graph.add_node("think", think)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "think")
    graph.add_conditional_edges("think", route)
    graph.add_edge("tools", "think")
    return graph.compile()


def gave_answer(messages: list[BaseMessage]) -> bool:
    last = messages[-1]
    return isinstance(last, AIMessage) and not last.tool_calls
