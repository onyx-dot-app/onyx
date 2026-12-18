"""Recorded transitions only. No scheduler, connector, credentials or inference dependencies."""

from onyx.db.seeding.models import (
    DemoAction,
    DemoRecord,
    DemoTransition,
    SeedPreset,
    SeedScope,
)

# A transition chooses a recorded outcome. No embedded command, URL or user-provided
# payload can be interpreted as work by a worker.
_EDGES: dict[str, dict[DemoAction, str]] = {
    "Ready": {"run": "Queued", "pause": "Paused"},
    "Paused": {"resume": "Ready"},
    "Queued": {"resume": "Running", "cancel": "Cancelled"},
    "Running": {"resume": "Awaiting approval", "cancel": "Cancelled"},
    "Awaiting approval": {
        "approve": "Succeeded",
        "reject": "Rejected",
        "cancel": "Cancelled",
    },
    "Cancelled": {"retry": "Queued"},
    "Rejected": {"retry": "Queued"},
    "Failed": {"retry": "Queued"},
    "Succeeded": {"run": "Queued", "pause": "Paused"},
    "Indexed": {"sync": "Indexing", "revoke": "Disconnected"},
    "Indexing": {"resume": "Indexed", "cancel": "Stopped"},
    "Stopped": {"retry": "Indexing"},
    "Index failed": {"retry": "Indexing", "revoke": "Disconnected"},
    "Disconnected": {"restore": "Indexed"},
    "Draft": {"submit": "Pending review"},
    "Pending review": {"approve": "Published", "reject": "Changes requested"},
    "Changes requested": {"submit": "Pending review"},
    "Published": {"update": "Draft", "revoke": "Draft"},
    "Available": {"install": "Installed"},
    "Installed": {"update": "Updated", "remove": "Removed"},
    "Updated": {"remove": "Removed"},
    "Removed": {"restore": "Available"},
    "Connected": {"revoke": "Expired"},
    "Expired": {"restore": "Connected"},
    "Restricted": {},
}


def record(
    scope: SeedScope, key: str, category: str, title: str, detail: str, state: str = ""
) -> DemoRecord:
    return DemoRecord(
        id=key,
        scope=scope,
        category=category,
        title=title,
        detail=detail,
        state=state,
        actions=list(_EDGES.get(state, {})),
    )


def simulate(rows: list[DemoRecord], change: DemoTransition) -> list[DemoRecord]:
    row = next((item for item in rows if item.id == change.id), None)
    if row is None or change.action not in _EDGES.get(row.state, {}):
        raise ValueError("That demo action is no longer available.")
    state = _EDGES[row.state][change.action]
    return [
        item.model_copy(update={"state": state, "actions": list(_EDGES[state])})
        if item is row
        else item
        for item in rows
    ]


def examples(scope: SeedScope, preset: SeedPreset) -> list[DemoRecord]:
    if preset == "empty":
        return []
    restricted = preset == "restricted"
    degraded = preset == "degraded"
    if scope == "admin":
        rows = [
            record(scope, "group", "Groups", "Product team", "Editors · 3 members"),
            record(scope, "guests", "Groups", "Reviewers", "Read only · no members"),
            record(
                scope,
                "analytics",
                "Analytics",
                "7-day activity",
                "Mon 18 · Tue 25 · Wed 0 · Thu 43 · Fri 31 · Sat 7 · Sun 2",
            ),
            record(
                scope,
                "usage",
                "Usage",
                "Monthly token budget",
                "98,340 / 100,000 tokens · projected overage"
                if degraded
                else "42,800 / 100,000 tokens · 126 chats",
            ),
            record(
                scope,
                "audit",
                "Audit log",
                "Access policy changed",
                "Product team · Editor → Viewer",
            ),
            record(
                scope,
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
                    scope,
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
                    scope,
                    f"connector-{i}",
                    "Connectors",
                    (
                        "Handbook",
                        "Support archive",
                        "Research notes",
                        "Roadmap",
                        "Partner wiki",
                    )[i % 5]
                    + (f" {i // 5 + 1}" if i >= 5 else ""),
                    f"{i + 1} attempts · {24 * (i + 1)} documents",
                    "Restricted"
                    if restricted
                    else "Index failed"
                    if degraded
                    else state,
                )
            )
        return rows
    if scope == "automations":
        return [
            record(
                scope,
                f"dev-task-{i}",
                "Automations",
                name,
                "Recorded run · no worker",
                "Restricted" if restricted else "Failed" if degraded else state,
            )
            for i, (name, state) in enumerate(
                [
                    ("Morning digest", "Succeeded"),
                    ("Weekly pipeline review", "Failed"),
                    ("Support queue recap", "Paused"),
                    ("Launch retrospective", "Succeeded"),
                    ("Design handoff", "Ready"),
                    ("Alert monitor", "Running"),
                    ("Invoice audit", "Queued"),
                    ("Status report", "Awaiting approval"),
                    ("Backlog cleanup", "Cancelled"),
                    ("Contract renewal reminder", "Paused"),
                ]
            )
        ]
    if scope == "chats":
        rows = [
            record(
                scope,
                "agent",
                "Background agent",
                "Research assistant",
                "Compare the release notes and open issues.",
                "Failed" if degraded else "Running",
            ),
            record(
                scope,
                "inbox",
                "Queued input",
                "Summarize the findings",
                "Waiting for the current response.",
                "Queued",
            ),
            record(
                scope,
                "approval",
                "Tool approval",
                "Post a status update",
                "Review the recorded action before continuing.",
                "Awaiting approval",
            ),
        ]
        if restricted:
            return [
                item.model_copy(update={"state": "Restricted", "actions": []})
                for item in rows
            ]
        if preset == "large":
            rows.extend(
                record(
                    scope,
                    f"inbox-{i}",
                    "Queued input",
                    f"Review attachment {i}",
                    "Waiting for the current response.",
                    "Queued",
                )
                for i in range(1, 21)
            )
        return rows
    if scope == "plugins":
        return [
            record(
                scope,
                "plugin",
                "Plugins",
                "Incident review",
                "Field guides · version 1.2",
                "Restricted" if restricted else "Installed",
            )
        ]
    if scope == "skills":
        return [
            record(
                scope,
                "review",
                "Skills",
                "Release notes",
                "Draft → review → publication",
                "Restricted" if restricted else "Pending review",
            )
        ]
    if scope == "integrations":
        return [
            record(
                scope,
                "connection",
                "Integrations",
                "Field notes",
                "Read access · credentials simulated",
                "Restricted" if restricted else "Expired" if degraded else "Connected",
            )
        ]
    return []
