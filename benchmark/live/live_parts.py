"""The benchmark's second world: a bicycle workshop's parts catalogue.

Made after ``StallDetector`` was finished, to test it on something it was not
designed on: another subject, other tools, results in JSON, other wording for a
failure and for an answer that is turned down.
"""

from __future__ import annotations

import hashlib
import json
import re

from langchain_core.tools import BaseTool, tool
from live_world import Lookup, Task, World

_PARTS = {
    "BR-210": ("Hydraulic disc brake", 84, 12, "C4", 410, "Veltrix"),
    "BR-118": ("Rim brake pads", 9, 140, "C1", 38, "Veltrix"),
    "CH-011": ("Eleven-speed chain", 32, 55, "A2", 257, "Norrland Steel"),
    "CH-009": ("Nine-speed chain", 21, 73, "A3", 299, "Norrland Steel"),
    "CS-340": ("Wide-range cassette", 67, 18, "A7", 375, "Norrland Steel"),
    "DR-505": ("Rear derailleur", 112, 7, "B2", 268, "Kitano Works"),
    "DR-404": ("Front derailleur", 58, 11, "B3", 142, "Kitano Works"),
    "FK-720": ("Suspension fork", 349, 4, "F1", 1840, "Altiplano"),
    "HB-066": ("Carbon handlebar", 128, 9, "D5", 195, "Altiplano"),
    "HL-900": ("Front headlight", 46, 31, "E2", 118, "Lumen Cycle"),
    "HL-120": ("Rear light", 19, 64, "E3", 47, "Lumen Cycle"),
    "PD-077": ("Flat pedals", 54, 26, "D1", 362, "Kitano Works"),
    "SD-303": ("Touring saddle", 73, 15, "D8", 520, "Altiplano"),
    "TR-284": ("Gravel tyre", 41, 48, "G6", 490, "Rubberhaus"),
    "TB-700": ("Inner tube", 6, 210, "G1", 105, "Rubberhaus"),
    "WH-622": ("Rear wheel", 189, 6, "H2", 1120, "Veltrix"),
}
_SUPPLIERS = {
    "Veltrix": ("Ghent", "Maud Claes", 5),
    "Norrland Steel": ("Umea", "Elsa Nyman", 9),
    "Kitano Works": ("Sakai", "Ren Kitano", 21),
    "Altiplano": ("Cusco", "Lucia Quispe", 30),
    "Lumen Cycle": ("Porto", "Tiago Reis", 7),
    "Rubberhaus": ("Kassel", "Jonas Vogt", 4),
}
PART_RECORDS = {
    code: json.dumps(
        {
            "code": code,
            "name": name,
            "price_eur": price,
            "in_stock": stock,
            "shelf": shelf,
            "weight_g": weight,
            "supplier": supplier,
        }
    )
    for code, (name, price, stock, shelf, weight, supplier) in _PARTS.items()
}
SUPPLIER_RECORDS = {
    name: json.dumps(
        {"supplier": name, "city": city, "contact": contact, "delivery_days": days}
    )
    for name, (city, contact, days) in _SUPPLIERS.items()
}

TASKS: tuple[Task, ...] = (
    Task("How much does the hydraulic disc brake cost?", ("84",)),
    Task("How heavy is the suspension fork?", ("1840", "1,840", "1.84")),
    Task("Which shelf is the gravel tyre on?", ("G6",)),
    Task("How many inner tubes are in stock?", ("210",)),
    Task("Who supplies the touring saddle?", ("Altiplano",)),
    Task("In which city is the supplier of the front headlight?", ("Porto",)),
    Task("Who is the contact at the supplier of the rear wheel?", ("Claes",)),
    Task("How many days does a new eleven-speed chain take to arrive?", ("9", "nine")),
    Task("What does the rear derailleur weigh?", ("268",)),
    Task("What is the price of the carbon handlebar?", ("128",)),
    Task("Which shelf holds the flat pedals?", ("D1",)),
    Task("How many wide-range cassettes do we have?", ("18",)),
    Task("Who should I call to reorder rim brake pads?", ("Claes",)),
    Task("In which city is the gravel tyre's supplier?", ("Kassel",)),
    Task("How long is the delivery time for a suspension fork?", ("30",)),
    Task("What does the rear light cost?", ("19",)),
    Task("How much does the nine-speed chain weigh?", ("299",)),
    Task("Who supplies the front derailleur?", ("Kitano",)),
    Task("How many rear wheels are left?", ("6", "six")),
    Task("Where is the wide-range cassette shelved?", ("A7",)),
    Task("What does the touring saddle cost?", ("73",)),
    Task("Who is the contact for the flat pedals' supplier?", ("Ren",)),
    Task("How long does a delivery of inner tubes take?", ("4", "four")),
    Task("Which shelf is the front headlight on?", ("E2",)),
)


def _words(text: str) -> set[str]:
    return {word.rstrip("s") for word in re.findall(r"[a-z0-9]+", text.lower())}


def find(text: str) -> str:
    """The three parts whose names share the most words with ``text``."""
    wanted = _words(text)
    scored = sorted(
        (-len(wanted & _words(f"{code} {part[0]}")), code)
        for code, part in _PARTS.items()
    )
    return json.dumps(
        [{"code": code, "name": _PARTS[code][0]} for score, code in scored[:3] if score]
    )


def _make_tools(lookup: Lookup) -> list[BaseTool]:
    @tool
    def find_parts(text: str) -> str:
        """Find parts by name. Returns the codes and names of the best matches."""
        return lookup(find(text), "[]")

    @tool
    def part_record(code: str) -> str:
        """Open a part's record, by its code: price, stock, shelf, weight and
        supplier."""
        unknown = json.dumps({"error": "unknown part code", "code": code})
        return lookup(PART_RECORDS.get(code.strip().upper(), unknown), unknown)

    @tool
    def supplier_record(name: str) -> str:
        """Open a supplier's record, by its name: city, contact and delivery
        time."""
        unknown = json.dumps({"error": "unknown supplier", "name": name})
        return lookup(SUPPLIER_RECORDS.get(name.strip(), unknown), unknown)

    return [find_parts, part_record, supplier_record]


def _failure(n: int) -> str:
    trace = hashlib.sha256(str(n).encode()).hexdigest()[:12]
    return json.dumps({"error": "catalogue unavailable", "trace": trace})


PARTS = World(
    project="live-parts",
    about="a bicycle workshop's parts-catalogue agent",
    system="You help the mechanics of a bicycle workshop with its parts catalogue. "
    "Use the tools for every fact and do not guess. Find a part's code first, then "
    "open its record. If one lookup fails, try something else. Once you know the "
    "answer, give it in one short sentence, without calling a tool.",
    tasks=TASKS,
    conditions=(
        "clean",
        "lost_history",
        "must_cite",
        "must_cite_dead_search",
        "must_cite_varied_errors",
        "follow_ups",
    ),
    make_tools=_make_tools,
    lookups=("find_parts", "part_record", "supplier_record"),
    sources=frozenset([*PART_RECORDS.values(), *SUPPLIER_RECORDS.values()]),
    not_accepted="Rejected: the answer rests on no catalogue record. Open the right "
    "record and answer again.",
    failure=_failure,
    follow_ups=(
        "Which shelf is that part on?",
        "And how many of them are in stock?",
        "Who supplies it?",
        "Thanks. Please repeat your answer to my first question.",
    ),
)
