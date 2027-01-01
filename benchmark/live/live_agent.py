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
from langchain_core.tools import BaseTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from live_wiki import PAGES, read, search
from pydantic import Field

CONDITIONS = {
    "clean": "every tool works",
    "dead_search": 'every lookup returns "No results found."',
    "varied_errors": "every lookup fails with a differently worded error",
    "lost_history": "a context-trimming bug: the model sees only the question",
    "must_cite": "every tool works, and an answer is sent back until the agent has "
    "read a page",
    "must_cite_dead_search": "as `must_cite`, but every lookup returns "
    '"No results found."',
}
# The conditions in which lookups work, so that going on looking can help.
WORKING = ("clean", "must_cite")
# A run still calling tools after this many model turns is ended.
MAX_TURNS = 10
# A small model can repeat itself without end; a reply is cut off here. The
# longest other reply in the committed runs is a fraction of this.
MAX_REPLY_TOKENS = 1024
LOOKUPS = ("search_wiki", "read_page")

SYSTEM = (
    "You answer questions about the company from its wiki. Look things up with the "
    "tools; never guess. Search results are cut short, so read the page. If a lookup "
    "does not help, try another before giving up. When you know the answer, reply "
    "with one short sentence and no tool call."
)
_NO_SOURCE = (
    "That answer was not accepted, because no wiki page was read to support it. "
    "Read one, then answer."
)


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


def build_tools(condition: str) -> list[BaseTool]:
    failures = itertools.count(1)

    def lookup(answer: str) -> str:
        if condition.endswith("dead_search"):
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
        return {"messages": [asked.invoke([SystemMessage(SYSTEM), *seen])]}

    def send_back(_state: _State) -> dict[str, Any]:
        return {"messages": [HumanMessage(_NO_SOURCE)]}

    def route(state: _State) -> str:
        history = state["messages"]
        turns = sum(isinstance(m, AIMessage) for m in history)
        if gave_answer(history, condition) or turns >= MAX_TURNS:
            return END
        last = history[-1]
        calls_tools = isinstance(last, AIMessage) and last.tool_calls
        return "tools" if calls_tools else "send_back"

    graph = StateGraph(_State)
    graph.add_node("think", think)
    graph.add_node("tools", ToolNode(tools))
    if condition.startswith("must_cite"):
        graph.add_node("send_back", send_back)
        graph.add_edge("send_back", "think")
    graph.add_edge(START, "think")
    graph.add_conditional_edges("think", route)
    graph.add_edge("tools", "think")
    return graph.compile()


def gave_answer(messages: list[BaseMessage], condition: str) -> bool:
    """Whether the run ended in an answer that the agent accepts."""
    last = messages[-1]
    if not isinstance(last, AIMessage) or last.tool_calls:
        return False
    return not condition.startswith("must_cite") or any(
        isinstance(m, ToolMessage) and m.content in PAGES.values() for m in messages
    )
