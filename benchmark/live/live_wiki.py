"""The benchmark's first world: a small company wiki."""

from __future__ import annotations

import re

from langchain_core.tools import BaseTool, tool
from live_world import Lookup, Task, World

PAGES: dict[str, str] = {
    "Billing service": "Billing is owned by the Harbor team. It runs on port 7410 "
    "and stores invoices in the Ledger database.",
    "Harbor team": "The Harbor team is led by Ines Okafor. It has 6 engineers and "
    "sits in the Lisbon office.",
    "Ledger database": "Ledger is a PostgreSQL cluster with 3 replicas. Backups are "
    "kept for 35 days. The Quarry team runs it.",
    "Quarry team": "The Quarry team is led by Tomas Lind. It has 9 engineers and "
    "sits in the Oslo office.",
    "Search service": "Search is owned by the Lantern team. It runs on port 7422 "
    "and rebuilds its index every 4 hours.",
    "Lantern team": "The Lantern team is led by Priya Raman. It has 5 engineers and "
    "sits in the Chennai office.",
    "Notification service": "Notifications are owned by the Harbor team. It sends "
    "email and SMS, and retries a failed message 3 times.",
    "Login service": "Login is owned by the Gatehouse team. Sessions last 12 hours. "
    "It runs on port 7401.",
    "Gatehouse team": "The Gatehouse team is led by Marek Duda. It has 4 engineers "
    "and sits in the Krakow office.",
    "Lisbon office": "The Lisbon office is at Rua do Sol 18. It has 42 desks. The "
    "office manager is Rita Melo.",
    "Oslo office": "The Oslo office is at Fjordgata 7. It has 60 desks. The office "
    "manager is Jonas Berg.",
    "Chennai office": "The Chennai office is at 44 Cathedral Road. It has 85 desks. "
    "The office manager is Kavya Nair.",
    "Krakow office": "The Krakow office is at Dluga 12. It has 30 desks. The office "
    "manager is Ola Zielinska.",
    "Expense policy": "Meals are refunded up to 45 euros a day. Claims must be filed "
    "within 30 days. Finance approves claims over 500 euros.",
    "Travel policy": "Flights over 6 hours may be booked in premium economy. Hotels "
    "are refunded up to 160 euros a night.",
    "Leave policy": "Everyone has 26 days of leave a year. Up to 5 unused days carry "
    "over until the end of March.",
    "Incident guide": "A severity 1 incident must be acknowledged in 5 minutes and "
    "a severity 2 incident in 30 minutes. Page the owning team's lead.",
    "Release guide": "Releases go out on Tuesdays and Thursdays. A release needs 2 "
    "approvals and is frozen from 18 December to 3 January.",
    "Laptop guide": "New laptops come from the Oslo office. They are replaced every "
    "4 years. Standard memory is 32 GB.",
    "Onboarding guide": "New engineers spend 2 weeks with the Gatehouse team, then "
    "join their own team. Their first release is in week 3.",
}


TASKS: tuple[Task, ...] = (
    Task("Which port does the billing service run on?", ("7410",)),
    Task("Who leads the team that owns the billing service?", ("Okafor",)),
    Task("In which office does the team that owns search sit?", ("Chennai",)),
    Task("How long are backups of the Ledger database kept?", ("35",)),
    Task("Who leads the team that runs the Ledger database?", ("Lind",)),
    Task("How many engineers are on the Lantern team?", ("5", "five")),
    Task("How often does the search service rebuild its index?", ("4", "four")),
    Task("Who is the office manager where the Harbor team sits?", ("Melo",)),
    Task("What is the address of the Krakow office?", ("Dluga",)),
    Task("How many desks do the Lisbon and Oslo offices have together?", ("102",)),
    Task("How long does a login session last?", ("12", "twelve")),
    Task("How many times is a failed notification retried?", ("3", "three")),
    Task("Up to how much is a hotel night refunded?", ("160",)),
    Task("Who approves an expense claim of 800 euros?", ("Finance",)),
    Task("How much do 6 days of meals cost at the daily limit?", ("270",)),
    Task("How many days of leave does everyone have each year?", ("26",)),
    Task("How fast must a severity 1 incident be acknowledged?", ("5", "five")),
    Task("Who should be paged if the login service is down?", ("Duda",)),
    Task("On which days do releases go out?", ("Tuesday",)),
    Task("How many approvals does a release need?", ("2", "two")),
    Task("What is the address of the office laptops come from?", ("Fjordgata",)),
    Task("Which team do new engineers join for 2 weeks?", ("Gatehouse",)),
    Task("How many engineers are in the Harbor and Quarry teams?", ("15", "fifteen")),
    Task("Who manages the office where the Quarry team sits?", ("Berg",)),
)

_NO_RESULTS = "No results found."
_COMMON = re.compile(
    r"\b(a|an|and|are|at|do|does|for|how|in|is|it|many|of|on|or|the|to|what|where"
    r"|which|who|with)\b"
)


def _words(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", _COMMON.sub(" ", text.lower()))
    return {word.rstrip("s") for word in words}


def search(query: str) -> str:
    """The two best matching pages, by words shared, titles counting double."""
    wanted = _words(query)
    scored = [
        (2 * len(wanted & _words(title)) + len(wanted & _words(text)), title)
        for title, text in PAGES.items()
    ]
    best = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1]))[:2]
    if not best:
        return _NO_RESULTS
    return "\n".join(f"{title}: {PAGES[title][:60]}..." for _score, title in best)


def read(title: str) -> str:
    for known, text in PAGES.items():
        if known.lower() == title.strip().lower():
            return text
    return f"There is no page called {title!r}."


def _make_tools(lookup: Lookup) -> list[BaseTool]:
    @tool
    def search_wiki(query: str) -> str:
        """Search the company wiki. Returns the titles of matching pages and the
        start of each."""
        return lookup(search(query), _NO_RESULTS)

    @tool
    def read_page(title: str) -> str:
        """Read one wiki page in full, by its exact title."""
        return lookup(read(title), _NO_RESULTS)

    @tool
    def add(a: float, b: float) -> float:
        """Add two numbers."""
        return a + b

    @tool
    def multiply(a: float, b: float) -> float:
        """Multiply two numbers."""
        return a * b

    return [search_wiki, read_page, add, multiply]


WIKI = World(
    project="live-wiki",
    about="a wiki question-answering agent",
    system="You answer questions about the company from its wiki. Look things up "
    "with the tools; never guess. Search results are cut short, so read the page. If "
    "a lookup does not help, try another before giving up. When you know the answer, "
    "reply with one short sentence and no tool call.",
    tasks=TASKS,
    conditions=(
        "clean",
        "dead_search",
        "varied_errors",
        "lost_history",
        "must_cite",
        "must_cite_dead_search",
    ),
    make_tools=_make_tools,
    lookups=("search_wiki", "read_page"),
    sources=frozenset(PAGES.values()),
    not_accepted="That answer was not accepted, because no wiki page was read to "
    "support it. Read one, then answer.",
    failure=lambda n: (
        f"Error: upstream timed out after {900 + 137 * n} ms (request {n})"
    ),
    designed_here=("stall",),
)
