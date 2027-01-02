"""Read-only fixtures for the development workspace."""

from onyx.db.seeding.mock_connector import CONNECTOR_TITLES
from onyx.db.seeding.models import DemoRecord, SeedPreset


def record(
    key: str, category: str, title: str, detail: str, state: str = ""
) -> DemoRecord:
    return DemoRecord(
        id=key,
        scope="admin",
        category=category,
        title=title,
        detail=detail,
        state=state,
    )


def admin_examples(preset: SeedPreset) -> list[DemoRecord]:
    if preset == "empty":
        return []
    restricted = preset == "restricted"
    degraded = preset == "degraded"
    rows = [
        record("group", "Groups", "Product team", "Editors · 3 members"),
        record("guests", "Groups", "Reviewers", "Read only · no members"),
        record(
            "analytics",
            "Analytics",
            "7-day activity",
            "Mon 18 · Tue 25 · Wed 0 · Thu 43 · Fri 31 · Sat 7 · Sun 2",
        ),
        record(
            "usage",
            "Usage",
            "Monthly token budget",
            "98,340 / 100,000 tokens · projected overage"
            if degraded
            else "42,800 / 100,000 tokens · 126 chats",
        ),
        record(
            "audit",
            "Audit log",
            "Access policy changed",
            "Product team · Editor → Viewer",
        ),
        record(
            "attempt",
            "Index attempts",
            "Handbook · attempt 3",
            "18 of 24 documents · 6 skipped · missing read access",
        ),
    ]
    for i in range(30 if preset == "large" else 3):
        role = ("Admin", "Member", "Suspended")[i % 3]
        rows.append(
            record(
                f"member-{i}",
                "Users",
                f"member-{i + 1}@example.invalid",
                f"Product team · {role}",
            )
        )
    for i in range(20 if preset == "large" else 5):
        state = ("Indexed", "Index failed", "Indexing", "Stopped", "Disconnected")[
            i % 5
        ]
        rows.append(
            record(
                f"connector-{i}",
                "Connectors",
                CONNECTOR_TITLES[i % len(CONNECTOR_TITLES)]
                + (
                    f" {i // len(CONNECTOR_TITLES) + 1}"
                    if i >= len(CONNECTOR_TITLES)
                    else ""
                ),
                f"{i + 1} attempts · {24 * (i + 1)} documents",
                "Restricted" if restricted else "Index failed" if degraded else state,
            )
        )
    return rows
