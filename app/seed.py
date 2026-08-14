"""
Builds a fresh SQLite database with the given schema and realistic,
reproducible seed data (fixed RNG seed -> identical DB every run, which
tests and examples/sample_run.md both depend on).

Seeding is deliberately split into two passes:

1. A handful of hand-authored "scenario" conversations that guarantee each
   example question in the brief has a real, non-empty, sensible answer
   (e.g. at least one complaint-tagged conversation mentions breakfast).
   Relying on randomness alone to produce these would make the demo
   flaky.
2. Randomized filler conversations for volume and realism, so the dataset
   isn't suspiciously minimal and results look like a real inbox.

`status` (staff-managed lifecycle: open/pending/closed) is assigned
independently of reply timing on purpose — it models how hotels actually
use it, and it demonstrates why "unanswered" could not have been
implemented as `status = 'unanswered'`: a conversation can be marked
`open` in the CRM sense while still very much awaiting a reply, and a
`closed` conversation's last message can technically be inbound (guest
said "thanks", nobody logs a reply to that). See DESIGN.md, "What
'unanswered' means".
"""

from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE conversations (
    id INTEGER PRIMARY KEY,
    guest_name TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('whatsapp','email','sms','web_chat','phone')),
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open','pending','closed'))
);

CREATE TABLE messages (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    direction TEXT NOT NULL CHECK (direction IN ('inbound','outbound')),
    body TEXT NOT NULL,
    sent_at TEXT NOT NULL
);

CREATE TABLE tags (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    label TEXT NOT NULL
);

CREATE INDEX idx_messages_conversation ON messages(conversation_id);
CREATE INDEX idx_messages_sent_at ON messages(sent_at);
CREATE INDEX idx_tags_conversation ON tags(conversation_id);
CREATE INDEX idx_conversations_created_at ON conversations(created_at);
"""

#: Fixed reference timestamp for reproducible callers (tests,
#: scripts/generate_sample_run.py). NOT used by default `build_database()`
#: calls — see its docstring for why.
FIXTURE_NOW = datetime(2026, 8, 12, 9, 0, 0)

CHANNELS = ["whatsapp", "email", "sms", "web_chat", "phone"]
STATUSES = ["open", "pending", "closed"]
TAG_POOL = [
    "complaint",
    "vip",
    "billing",
    "maintenance",
    "positive-feedback",
    "housekeeping",
    "booking-change",
]

GUEST_NAMES = [
    "Maria Gonzalez", "James Whitfield", "Aiko Tanaka", "Liam O'Connor",
    "Fatima Al-Sayed", "Noah Bergström", "Priya Nair", "Lucas Ferreira",
    "Chen Wei", "Sofia Rossi", "David Kim", "Elena Petrova", "Omar Haddad",
    "Grace Mensah", "Tom Fischer", "Isabela Santos", "Ravi Shankar",
    "Anna Kowalski", "Mohammed Farsi", "Julia Novak", "Ethan Brooks",
    "Nadia Ibrahim", "Karl Jansen", "Wei Zhang", "Camille Dubois",
]

TOPIC_EXCHANGES: dict[str, list[tuple[str, str]]] = {
    "breakfast_hours": [
        ("inbound", "Hi, does the breakfast buffet start at 7am or 8am?"),
        ("outbound", "Good morning! Breakfast is served from 7:00 to 10:30am in the main restaurant."),
    ],
    "breakfast_compliment": [
        ("inbound", "Just wanted to say the breakfast this morning was amazing, especially the pastries."),
        ("outbound", "Thank you so much for the kind words, we'll pass them along to the kitchen team!"),
    ],
    "breakfast_complaint": [
        ("inbound", "The breakfast this morning was cold and half the buffet was empty by 9am, quite disappointing for what we're paying."),
        ("outbound", "We're very sorry to hear that. I've flagged this with our restaurant manager and would like to offer you a complimentary breakfast tomorrow."),
        ("inbound", "That would be appreciated, thank you."),
    ],
    "wifi": [
        ("inbound", "The wifi in our room isn't working, can someone help?"),
        ("outbound", "I've sent our maintenance team to check the wifi in your room right away."),
    ],
    "late_checkout": [
        ("inbound", "We'd like to request a late checkout for tomorrow, is that possible?"),
        ("outbound", "Late checkout until 1pm has been arranged for you at no extra charge."),
        ("inbound", "Perfect, thank you!"),
    ],
    "noise_complaint": [
        ("inbound", "The room next door is extremely noisy, we couldn't sleep at all last night. This is unacceptable."),
        ("outbound", "We're very sorry for the disturbance. We've spoken to the guests next door and moved you to a quieter room if you'd like."),
    ],
    "towels": [
        ("inbound", "Can I get an extra set of towels sent up to our room?"),
        ("outbound", "Extra towels are on their way to your room now."),
    ],
    "double_charge": [
        ("inbound", "I was charged twice for my stay, can you please look into this? This is really frustrating."),
        ("outbound", "We sincerely apologize for the billing error. We've confirmed the duplicate charge and a refund is being issued today."),
        ("inbound", "Thank you for sorting it out quickly."),
    ],
    "pool_hours": [
        ("inbound", "What time does the pool close?"),
        ("outbound", "The pool is open until 9pm daily, weather permitting."),
    ],
    "shuttle": [
        ("inbound", "Do you have a shuttle service to the airport?"),
        ("outbound", "Yes, our shuttle runs every hour on the hour to the airport, no reservation needed."),
    ],
    "ac_broken": [
        ("inbound", "The air conditioning in our room is not working and it's very hot."),
        ("outbound", "We're sending someone up immediately to fix the air conditioning, sorry for the inconvenience."),
    ],
    "crib": [
        ("inbound", "Could we get a crib for the baby delivered to the room?"),
        ("outbound", "Of course, a crib will be delivered to your room within the hour."),
    ],
    "parking": [
        ("inbound", "Is parking included or is there an extra fee?"),
        ("outbound", "Parking is complimentary for all registered guests."),
    ],
    "hygiene_complaint": [
        ("inbound", "We found a hair in the bathroom when we checked in, this is unacceptable for the price we paid."),
        ("outbound", "We sincerely apologize, housekeeping has been notified and your room will be re-cleaned right away."),
    ],
    "booking_change": [
        ("inbound", "We need to move our reservation back by one night, is that possible?"),
        ("outbound", "I've updated your reservation, your new check-in date is confirmed."),
        ("inbound", "Great, thanks for the quick help."),
    ],
    "general_thanks": [
        ("inbound", "We loved our stay, thank you for the wonderful service!"),
        ("outbound", "It was a pleasure hosting you, we hope to see you again soon!"),
    ],
}

# topic -> tags it's plausible to attach
TOPIC_TAGS: dict[str, list[str]] = {
    "breakfast_complaint": ["complaint"],
    "noise_complaint": ["complaint"],
    "double_charge": ["complaint", "billing"],
    "hygiene_complaint": ["complaint", "housekeeping"],
    "ac_broken": ["maintenance"],
    "wifi": ["maintenance"],
    "general_thanks": ["positive-feedback"],
    "breakfast_compliment": ["positive-feedback"],
    "booking_change": ["booking-change"],
}


@dataclass
class ScenarioConversation:
    guest_name: str
    channel: str
    status: str
    days_ago: int
    topics: list[str]
    extra_tags: list[str] = field(default_factory=list)
    truncate_last_reply: bool = False  # drop the final outbound msg -> unanswered


# Hand-authored scenarios guaranteeing every example question has a
# meaningful, non-empty answer. See module docstring.
SCENARIOS = [
    # -> "unanswered conversations from the last 7 days"
    ScenarioConversation("Maria Gonzalez", "whatsapp", "open", days_ago=2,
                          topics=["wifi"], truncate_last_reply=True),
    ScenarioConversation("James Whitfield", "email", "open", days_ago=5,
                          topics=["ac_broken"], truncate_last_reply=True),
    ScenarioConversation("Aiko Tanaka", "web_chat", "pending", days_ago=1,
                          topics=["late_checkout"], truncate_last_reply=True),
    # answered recent conversation, to prove the filter discriminates
    ScenarioConversation("Liam O'Connor", "sms", "closed", days_ago=3,
                          topics=["towels"]),

    # -> "conversations tagged 'complaint' where guest mentioned breakfast"
    ScenarioConversation("Fatima Al-Sayed", "email", "pending", days_ago=10,
                          topics=["breakfast_complaint"]),
    ScenarioConversation("Noah Bergström", "web_chat", "closed", days_ago=20,
                          topics=["breakfast_complaint", "double_charge"],
                          extra_tags=["vip"]),
    # complaint-tagged but NOT about breakfast, to prove AND (not just tag) is applied
    ScenarioConversation("Priya Nair", "whatsapp", "closed", days_ago=15,
                          topics=["noise_complaint"]),
    # mentions breakfast but is NOT tagged complaint, to prove tag is required too
    ScenarioConversation("Lucas Ferreira", "phone", "closed", days_ago=8,
                          topics=["breakfast_hours"]),
]

FILLER_TOPIC_KEYS = list(TOPIC_EXCHANGES.keys())


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _insert_conversation(
    cur: sqlite3.Cursor,
    rng: random.Random,
    guest_name: str,
    channel: str,
    status: str,
    created_at: datetime,
    topics: list[str],
    tags: list[str],
    truncate_last_reply: bool = False,
) -> None:
    cur.execute(
        "INSERT INTO conversations (guest_name, channel, created_at, status) "
        "VALUES (?, ?, ?, ?)",
        (guest_name, channel, _iso(created_at), status),
    )
    conversation_id = cur.lastrowid

    t = created_at
    all_exchanges: list[tuple[str, str]] = []
    for topic in topics:
        all_exchanges.extend(TOPIC_EXCHANGES[topic])

    if truncate_last_reply:
        while all_exchanges and all_exchanges[-1][0] == "outbound":
            all_exchanges.pop()

    for direction, body in all_exchanges:
        t = t + timedelta(minutes=rng.randint(2, 240))
        cur.execute(
            "INSERT INTO messages (conversation_id, direction, body, sent_at) "
            "VALUES (?, ?, ?, ?)",
            (conversation_id, direction, body, _iso(t)),
        )

    for label in tags:
        cur.execute(
            "INSERT INTO tags (conversation_id, label) VALUES (?, ?)",
            (conversation_id, label),
        )


def build_database(
    path: str | Path,
    seed: int = 42,
    filler_count: int = 40,
    now: datetime | None = None,
) -> None:
    """
    `now` anchors every conversation's timestamps (via `days_ago` offsets)
    and defaults to the real wall-clock time. That default matters: if it
    were hardcoded to a fixed past date instead, a freshly-regenerated
    "live demo" database would silently go stale — a fixed calendar date
    doesn't stay within "the last 7 days" of whatever today actually is
    when someone runs `python -m app.cli` weeks from now. Callers that
    need byte-for-byte reproducibility (tests, examples/sample_run.md)
    pass a fixed `now` explicitly — see FIXTURE_NOW below — rather than
    relying on a baked-in default that would make the *product* stale to
    keep the *test fixture* stable.
    """
    path = Path(path)
    if path.exists():
        path.unlink()

    conn = sqlite3.connect(path)
    rng = random.Random(seed)
    now = now or datetime.now()

    try:
        cur = conn.cursor()
        cur.executescript(SCHEMA_SQL)

        for scenario in SCENARIOS:
            created_at = now - timedelta(days=scenario.days_ago, hours=rng.randint(0, 8))
            auto_tags = [
                tag
                for topic in scenario.topics
                for tag in TOPIC_TAGS.get(topic, [])
            ]
            tags = sorted(set(auto_tags + scenario.extra_tags))
            _insert_conversation(
                cur, rng, scenario.guest_name, scenario.channel, scenario.status,
                created_at, scenario.topics, tags, scenario.truncate_last_reply,
            )

        for _ in range(filler_count):
            guest_name = rng.choice(GUEST_NAMES)
            channel = rng.choice(CHANNELS)
            status = rng.choice(STATUSES)
            days_ago = rng.randint(0, 59)
            created_at = now - timedelta(days=days_ago, hours=rng.randint(0, 20))
            topic_count = rng.choice([1, 1, 1, 2])
            topics = rng.sample(FILLER_TOPIC_KEYS, k=topic_count)
            auto_tags = [tag for topic in topics for tag in TOPIC_TAGS.get(topic, [])]
            tags = sorted(set(auto_tags))
            if rng.random() < 0.1:
                tags.append("vip")
            # ~20% of conversations end without a staff reply
            truncate = rng.random() < 0.2
            _insert_conversation(
                cur, rng, guest_name, channel, status, created_at, topics, tags, truncate,
            )

        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "data/hotel.db"
    build_database(target)
    print(f"Seeded database at {target}")
