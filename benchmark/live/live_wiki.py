"""The world the live benchmark's agent works in: a small company wiki, and
questions that take one to three lookups to answer. Invented, so a model has
to look things up rather than remember them."""

from __future__ import annotations

import re
from dataclasses import dataclass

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


@dataclass(frozen=True)
class Task:
    question: str
    # Any one of these in the reply counts as a right answer.
    answers: tuple[str, ...]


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


def is_right(task: Task, reply: str) -> bool:
    return any(
        re.search(rf"(?<!\w){re.escape(answer)}", reply, re.IGNORECASE)
        for answer in task.answers
    )
