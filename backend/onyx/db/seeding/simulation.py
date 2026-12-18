"""Read-only fixtures for the development workspace."""

from onyx.db.seeding.mock_connector import CONNECTOR_TITLES
from onyx.db.seeding.models import DemoRecord, SeedPreset, SeedScope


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
    )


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
                    CONNECTOR_TITLES[i % len(CONNECTOR_TITLES)]
                    + (
                        f" {i // len(CONNECTOR_TITLES) + 1}"
                        if i >= len(CONNECTOR_TITLES)
                        else ""
                    ),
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
                prompt,
                "Restricted" if restricted else "Failed" if degraded else state,
            )
            for i, (name, prompt, state) in enumerate(
                [
                    (
                        "Morning digest",
                        "Summarize overnight activity and list urgent follow-ups.",
                        "Succeeded",
                    ),
                    (
                        "Weekly pipeline review",
                        "Compare open deals against last Monday and flag changes.",
                        "Failed",
                    ),
                    (
                        "Support queue recap",
                        "Group new tickets by severity and highlight owners.",
                        "Paused",
                    ),
                    (
                        "Launch retrospective",
                        "Collect launch feedback and summarize open questions.",
                        "Succeeded",
                    ),
                    (
                        "Design handoff",
                        "List new review requests with links to the latest drafts.",
                        "Ready",
                    ),
                    (
                        "Alert monitor",
                        "Summarize new alerts and group duplicate events.",
                        "Running",
                    ),
                    (
                        "Invoice audit",
                        "Check recent invoices for missing tax codes.",
                        "Queued",
                    ),
                    (
                        "Status report",
                        "Draft this week's status report for approval.",
                        "Awaiting approval",
                    ),
                    (
                        "Backlog cleanup",
                        "Find stale issues and suggest labels.",
                        "Cancelled",
                    ),
                    (
                        "Contract renewal reminder",
                        "List contracts expiring in the next month.",
                        "Paused",
                    ),
                ]
            )
        ]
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


def automation_answer(task_id: str) -> str:
    return {
        "dev-task-0": "Three overnight alerts cleared. **Follow up** with Support on the remaining sign-in issue before 10 AM.",
        "dev-task-1": "Two opportunities advanced to review. The renewal for Northwind is still missing an owner.",
        "dev-task-2": "12 tickets arrived. Two are urgent, both assigned to the identity team. The remaining ten are routine requests.",
        "dev-task-3": "Launch feedback favors the new navigation. Confirm keyboard shortcuts and finish the accessibility review.",
        "dev-task-4": "The sidebar and mobile layout are ready for review. The empty state still needs copy.",
        "dev-task-5": "Four alerts share one cause. The staging database ran out of connections during a deploy.",
        "dev-task-6": "Invoices 101 and 104 are missing tax codes. Confirm the billing region with Finance.",
        "dev-task-7": "The team shipped the import wizard. Next week we will test larger files and resolve two accessibility issues.",
        "dev-task-8": "Five issues have had no activity for 90 days. Review them with the component owners before closing.",
        "dev-task-9": "Two contracts renew this month. Ask Procurement for quotes and confirm seat counts with the owners.",
    }[task_id]
