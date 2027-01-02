"""The live benchmark's agent as a CrewAI crew: the same model, wiki, tools and
faults as ``live_agent.py``, with CrewAI running the loop."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

# Before CrewAI is imported: it reports usage to its makers otherwise.
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from crewai import Agent, Crew, Task
from crewai.hooks.llm_hooks import (
    LLMCallHookContext,
    register_before_llm_call_hook,
    unregister_before_llm_call_hook,
)
from crewai.llms.base_llm import BaseLLM, LLMCallType, llm_call_context
from crewai.tools import BaseTool as CrewTool
from crewai.tools.base_tool import Tool
from langchain_core.tools import BaseTool
from live_agent import MAX_TURNS, ask_ollama
from live_wiki import WIKI
from pydantic import PrivateAttr

from trazo.integrations.crewai import instrument


class OllamaCrewLLM(BaseLLM):
    """The smallest CrewAI model that lets Ollama call tools."""

    seed: int = 0
    _turn: int = PrivateAttr(default=0)

    def supports_function_calling(self) -> bool:
        return True

    def call(
        self,
        messages: Any,
        tools: Any = None,
        callbacks: Any = None,
        available_functions: Any = None,
        from_task: Any = None,
        from_agent: Any = None,
        response_model: Any = None,
    ) -> Any:
        with llm_call_context():
            self._emit_call_started_event(
                messages=messages, from_task=from_task, from_agent=from_agent
            )
            content, asked, usage = ask_ollama(
                base_url=str(self.base_url),
                model=self.model,
                messages=_to_ollama(self._format_messages(messages)),
                tools=tools or [],
                # A new seed each turn, as in ``live_agent.build_agent``.
                seed=self.seed + self._turn,
            )
            self._turn += 1
            # CrewAI raises on an empty reply, where LangGraph just ends.
            reply: Any = content or "(no answer)"
            if asked:
                reply = [
                    {
                        "id": f"call_{self._turn}_{n}",
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"]),
                        },
                    }
                    for n, call in enumerate(asked)
                ]
            self._emit_call_completed_event(
                response=reply,
                call_type=LLMCallType.TOOL_CALL if asked else LLMCallType.LLM_CALL,
                from_task=from_task,
                from_agent=from_agent,
                messages=messages,
                usage=usage,
            )
            return reply


def _to_ollama(messages: list[Any]) -> list[dict[str, Any]]:
    sent = []
    for message in messages:
        out = {"role": message["role"], "content": str(message["content"] or "")}
        if calls := message.get("tool_calls"):
            out["tool_calls"] = [
                {
                    "function": {
                        "name": call["function"]["name"],
                        "arguments": json.loads(call["function"]["arguments"]),
                    }
                }
                for call in calls
            ]
        sent.append(out)
    return sent


@contextmanager
def _history_lost() -> Iterator[None]:
    """The model is asked with the instructions and the question alone."""

    def trim(context: LLMCallHookContext) -> None:
        del context.messages[2:]

    register_before_llm_call_hook(trim)
    try:
        yield
    finally:
        unregister_before_llm_call_hook(trim)


def run_crew(
    llm: OllamaCrewLLM,
    tools: list[BaseTool],
    condition: str,
    question: str,
    tags: dict[str, Any] | None,
) -> str:
    """Runs the instrumented crew, for its answer."""
    crew_tools: list[CrewTool] = [Tool.from_langchain(t) for t in tools]
    agent = Agent(
        role="Company wiki assistant",
        goal="Answer the question from the wiki",
        backstory=WIKI.system,
        llm=llm,
        tools=crew_tools,
        max_iter=MAX_TURNS,
        allow_delegation=False,
        verbose=False,
    )
    task = Task(description=question, expected_output="One short sentence", agent=agent)
    crew = Crew(agents=[agent], tasks=[task], verbose=False)
    with _history_lost() if condition == "lost_history" else nullcontext():
        return str(instrument(crew, tags=tags).kickoff().raw)
