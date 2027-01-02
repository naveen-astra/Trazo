"""What a world of the live benchmark is made of: somewhere to look things up,
and questions that take one to three lookups to answer. Everything in one is
invented, so a model has to look it up rather than remember it."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from langchain_core.tools import BaseTool

# Every lookup's result passes through one of these, which is where a fault is
# put in: ``(what was found, what finding nothing looks like) -> result``.
Lookup = Callable[[str, str], str]


@dataclass(frozen=True)
class Task:
    question: str
    # Any one of these in the reply counts as a right answer.
    answers: tuple[str, ...]


@dataclass(frozen=True)
class World:
    # The recordings' project.
    project: str
    about: str
    system: str
    tasks: tuple[Task, ...]
    conditions: tuple[str, ...]
    make_tools: Callable[[Lookup], list[BaseTool]]
    # The tools that look things up.
    lookups: tuple[str, ...]
    # The results an answer may rest on, and what is said to one without any.
    sources: frozenset[str]
    not_accepted: str
    # How the n-th lookup fails when none works.
    failure: Callable[[int], str]
    # Detectors designed on runs in this world, which it cannot test fairly.
    designed_here: tuple[str, ...] = ()
    # What a user goes on to ask under `follow_ups`.
    follow_ups: tuple[str, ...] = ()


def is_right(task: Task, reply: str) -> bool:
    return any(
        re.search(rf"(?<!\w){re.escape(answer)}", reply, re.IGNORECASE)
        for answer in task.answers
    )
