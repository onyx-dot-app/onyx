"""The mock instance: its records, who can read them, and the Table API reads.

All state lives in one process. Run one worker.
"""

import hashlib
import random
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from pydantic import BaseModel

from .models import (
    FaultRule,
    GenerateRequest,
    InstanceSettings,
    MockArticle,
    MockBlock,
    MockCategory,
    MockFieldAcl,
    MockKnowledgeBase,
    MockTable,
    MockUser,
    MockUserCriteria,
    PagingSettings,
    Seed,
    now_utc,
)
from .query import ParsedQuery, Row, filter_and_sort, sys_ids_in_query

# The Table API's default page size.
DEFAULT_LIMIT = 10_000

KB_KNOWLEDGE = "kb_knowledge"
KB_KNOWLEDGE_BASE = "kb_knowledge_base"
KB_CATEGORY = "kb_category"
KB_BLOCK = "kb_knowledge_block"
USER_CRITERIA = "user_criteria"
KB_CAN_READ = "kb_uc_can_read_mtom"
KB_CANNOT_READ = "kb_uc_cannot_read_mtom"
SECURITY_ACL = "sys_security_acl"
SYS_USER = "sys_user"
SYS_DB_OBJECT = "sys_db_object"
SYS_USER_ROLE = "sys_user_role"
SYS_USER_HAS_ROLE = "sys_user_has_role"
# A query value that the instance replaces with the caller's sys_id.
CURRENT_USER_ID = "javascript:gs.getUserID()"

# Tables that only an admin can read.
_ADMIN_TABLES = frozenset({USER_CRITERIA, KB_CAN_READ, KB_CANNOT_READ, SECURITY_ACL})

# field -> the table it references, per table.
REFERENCE_FIELDS: dict[str, dict[str, str]] = {
    KB_KNOWLEDGE: {
        "kb_knowledge_base": KB_KNOWLEDGE_BASE,
        "kb_category": KB_CATEGORY,
        "author": SYS_USER,
    },
    KB_CATEGORY: {"kb_knowledge_base": KB_KNOWLEDGE_BASE, "parent_id": KB_CATEGORY},
    KB_CAN_READ: {
        "kb_knowledge_base": KB_KNOWLEDGE_BASE,
        "user_criteria": USER_CRITERIA,
    },
    KB_CANNOT_READ: {
        "kb_knowledge_base": KB_KNOWLEDGE_BASE,
        "user_criteria": USER_CRITERIA,
    },
}

SUPPORTED_TABLES = frozenset(
    {
        KB_KNOWLEDGE,
        KB_KNOWLEDGE_BASE,
        KB_CATEGORY,
        KB_BLOCK,
        USER_CRITERIA,
        KB_CAN_READ,
        KB_CANNOT_READ,
        SECURITY_ACL,
        SYS_USER,
        SYS_DB_OBJECT,
        SYS_USER_ROLE,
        SYS_USER_HAS_ROLE,
    }
)


def table_sys_id(name: str) -> str:
    return hashlib.md5(name.encode()).hexdigest()


def role_sys_id(name: str) -> str:
    return hashlib.md5(f"role:{name}".encode()).hexdigest()


def format_datetime(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _flag(value: bool) -> str:
    return "true" if value else "false"


class TableNotReadable(Exception):
    """The user's roles cannot read the table at all (a 403)."""


class TablePage(BaseModel):
    rows: list[Row]
    # Rows that matched the query, before the ACL filter.
    total_before_acl: int
    total_after_acl: int
    # None: no more rows.
    next_offset: int | None


class IdBatch(BaseModel):
    """One `sys_idIN` read: who asked, which table, how many ids."""

    user_name: str
    table: str
    size: int


class StatsView(BaseModel):
    requests_by_route: dict[str, int]
    requests_by_user: dict[str, int]
    requests_by_table: dict[str, int]
    requests_by_token: dict[str, int]
    rows_by_user: dict[str, int]
    # user_name -> table -> every field a request asked for.
    fields_by_user: dict[str, dict[str, list[str]]]
    id_batches: list[IdBatch]
    token_requests_by_grant: dict[str, int]
    fault_hits: int


class Stats:
    """Call counters. A test reads them through `GET /_mock/stats`."""

    def __init__(self) -> None:
        self.requests_by_route: Counter[str] = Counter()
        self.requests_by_user: Counter[str] = Counter()
        self.requests_by_table: Counter[str] = Counter()
        self.requests_by_token: Counter[str] = Counter()
        self.rows_by_user: Counter[str] = Counter()
        self.fields_by_user: defaultdict[str, defaultdict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self.id_batches: list[IdBatch] = []
        self.token_requests_by_grant: Counter[str] = Counter()
        self.fault_hits = 0

    def view(self, user_name: str | None = None, token: str | None = None) -> StatsView:
        def only(counter: Counter[str], key: str | None) -> dict[str, int]:
            if key is None:
                return dict(counter)
            return {key: counter[key]} if key in counter else {}

        return StatsView(
            requests_by_route=dict(self.requests_by_route),
            requests_by_user=only(self.requests_by_user, user_name),
            requests_by_table=dict(self.requests_by_table),
            requests_by_token=only(self.requests_by_token, token),
            rows_by_user=only(self.rows_by_user, user_name),
            fields_by_user={
                user: {table: sorted(fields) for table, fields in tables.items()}
                for user, tables in self.fields_by_user.items()
                if user_name is None or user == user_name
            },
            id_batches=[
                b
                for b in self.id_batches
                if user_name is None or b.user_name == user_name
            ],
            token_requests_by_grant=dict(self.token_requests_by_grant),
            fault_hits=self.fault_hits,
        )


class MockInstance:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.users: dict[str, MockUser] = {}
            self.criteria: dict[str, MockUserCriteria] = {}
            self.knowledge_bases: dict[str, MockKnowledgeBase] = {}
            self.categories: dict[str, MockCategory] = {}
            self.articles: dict[str, MockArticle] = {}
            self.blocks: dict[str, MockBlock] = {}
            self.field_acls: dict[str, MockFieldAcl] = {}
            self.tables: dict[str, MockTable] = {
                name: MockTable(name=name) for name in SUPPORTED_TABLES
            }
            self.settings = InstanceSettings()
            self.paging = PagingSettings()
            self.faults: list[FaultRule] = []
            self.stats = Stats()

    def seed(self, seed: Seed) -> None:
        with self.lock:
            self.users.update({u.user_name: u for u in seed.users})
            self.criteria.update({c.sys_id: c for c in seed.criteria})
            self.knowledge_bases.update({k.sys_id: k for k in seed.knowledge_bases})
            self.categories.update({c.sys_id: c for c in seed.categories})
            self.articles.update({a.sys_id: a for a in seed.articles})
            self.blocks.update({b.sys_id: b for b in seed.blocks})
            self.field_acls.update({a.sys_id: a for a in seed.field_acls})
            self.tables.update({t.name: t for t in seed.tables})
            self.settings = seed.settings

    def generate(self, request: GenerateRequest) -> Seed:
        """A corpus from a seed. Every user can read the unrestricted records;
        a restricted record needs membership in one group."""
        rng = random.Random(request.seed)

        def sys_id(kind: str, index: int) -> str:
            return f"{kind}{request.seed:04x}{index:08x}".ljust(32, "0")[:32]

        groups = [f"group_{g}" for g in range(request.groups)]
        criteria = [
            MockUserCriteria(
                sys_id=sys_id("c", g), name=f"Members of {group}", groups=[group]
            )
            for g, group in enumerate(groups)
        ]
        users = [
            MockUser(
                user_name=f"user{u}",
                sys_id=sys_id("a", u),
                email=f"user{u}@example.com",
                name=f"User {u}",
                password=f"password{u}",
                groups=[groups[u % len(groups)]] if groups else [],
            )
            for u in range(request.users)
        ]
        kbs: list[MockKnowledgeBase] = []
        categories: list[MockCategory] = []
        for k in range(request.knowledge_bases):
            restricted = criteria and rng.random() < request.restricted_share
            kb = MockKnowledgeBase(
                sys_id=sys_id("b", k),
                title=f"Knowledge base {k}",
                can_read=[rng.choice(criteria).sys_id] if restricted else [],
            )
            kbs.append(kb)
            categories.extend(
                MockCategory(
                    sys_id=sys_id("d", k * 1000 + c),
                    label=f"Category {k}.{c}",
                    kb_knowledge_base=kb.sys_id,
                )
                for c in range(request.categories_per_kb)
            )
        start = datetime(2026, 1, 1, tzinfo=now_utc().tzinfo)
        articles: list[MockArticle] = []
        for a in range(request.articles):
            kb = kbs[a % len(kbs)]
            kb_categories = [c for c in categories if c.kb_knowledge_base == kb.sys_id]
            restricted = criteria and rng.random() < request.restricted_share
            updated = start + timedelta(minutes=a)
            articles.append(
                MockArticle(
                    sys_id=sys_id("e", a),
                    number=f"KB{a:07d}",
                    kb_knowledge_base=kb.sys_id,
                    kb_category=rng.choice(kb_categories).sys_id
                    if kb_categories
                    else None,
                    short_description=f"Article {a}",
                    text=f"<p>Body of article {a}.</p>",
                    can_read_user_criteria=(
                        [rng.choice(criteria).sys_id] if restricted else []
                    ),
                    sys_created_on=updated,
                    sys_updated_on=updated,
                )
            )
        seed = Seed(
            users=users,
            criteria=criteria,
            knowledge_bases=kbs,
            categories=categories,
            articles=articles,
            settings=self.settings,
        )
        with self.lock:
            self.reset()
            self.seed(seed)
        return seed

    # Access rules

    def _criteria_matches(self, user: MockUser, criteria_id: str) -> bool:
        criteria = self.criteria.get(criteria_id)
        if criteria is None:
            return False
        checks: list[bool] = []
        if criteria.users:
            checks.append(
                user.user_name in criteria.users or user.sys_id in criteria.users
            )
        if criteria.groups:
            checks.append(bool(set(criteria.groups) & set(user.groups)))
        if criteria.roles:
            checks.append(bool(set(criteria.roles) & set(user.roles)))
        if criteria.companies:
            checks.append(user.company in criteria.companies)
        if criteria.departments:
            checks.append(user.department in criteria.departments)
        if criteria.script_result is not None:
            checks.append(criteria.script_result.get(user.user_name, False))
        if not checks:
            return False
        return all(checks) if criteria.match_all else any(checks)

    def _passes_criteria(
        self, user: MockUser, can_read: list[str], cannot_read: list[str]
    ) -> bool:
        if any(self._criteria_matches(user, c) for c in cannot_read):
            return False
        if not can_read:
            return not self.settings.block_access_with_no_user_criteria
        return any(self._criteria_matches(user, c) for c in can_read)

    def can_read_kb(self, user: MockUser, kb: MockKnowledgeBase | None) -> bool:
        if kb is None:
            return False
        if user.is_admin:
            return True
        return self._passes_criteria(user, kb.can_read, kb.cannot_read)

    def can_read_article(self, user: MockUser, article: MockArticle) -> bool:
        if user.is_admin or not self.settings.table_api_applies_user_criteria:
            return True
        return self.can_read_kb(
            user, self.knowledge_bases.get(article.kb_knowledge_base)
        ) and self._passes_criteria(
            user, article.can_read_user_criteria, article.cannot_read_user_criteria
        )

    def _can_read_row(self, user: MockUser, table: str, sys_id: str) -> bool:
        if user.is_admin:
            return True
        if table == KB_KNOWLEDGE:
            return self.can_read_article(user, self.articles[sys_id])
        if table == KB_KNOWLEDGE_BASE:
            return self.can_read_kb(user, self.knowledge_bases[sys_id])
        if table == KB_CATEGORY:
            return self.can_read_kb(
                user,
                self.knowledge_bases.get(self.categories[sys_id].kb_knowledge_base),
            )
        if table == KB_BLOCK:
            block = self.blocks[sys_id]
            return self._passes_criteria(user, block.can_read, block.cannot_read)
        if table == SYS_USER_HAS_ROLE:
            return sys_id.startswith(user.sys_id[:16])
        return True

    def _admin_only(self, table: str) -> bool:
        if table == SECURITY_ACL and self.settings.acl_table_open_to_all:
            return False
        return table in _ADMIN_TABLES

    def _hidden_fields(self, user: MockUser, table: str) -> set[str]:
        """Fields whose read ACL the user fails. `*` hides every field."""
        if user.is_admin:
            return set()
        hidden: set[str] = set()
        for acl in self.field_acls.values():
            if (
                acl.active
                and acl.table in (table, "*")
                and not set(acl.roles) & set(user.roles)
            ):
                hidden.add(acl.field)
        return hidden

    # Rows

    def _raw_rows(self, table: str) -> list[Row]:
        if table == KB_KNOWLEDGE:
            return [
                {
                    "sys_id": a.sys_id,
                    "number": a.number,
                    "kb_knowledge_base": a.kb_knowledge_base,
                    "kb_category": a.kb_category or "",
                    "short_description": a.short_description,
                    "text": a.text,
                    "workflow_state": a.workflow_state.value,
                    "active": _flag(a.active),
                    "valid_to": a.valid_to or "",
                    "author": a.author or "",
                    "can_read_user_criteria": ",".join(a.can_read_user_criteria),
                    "cannot_read_user_criteria": ",".join(a.cannot_read_user_criteria),
                    "sys_created_on": format_datetime(a.sys_created_on),
                    "sys_updated_on": format_datetime(a.sys_updated_on),
                }
                for a in self.articles.values()
            ]
        if table == KB_KNOWLEDGE_BASE:
            return [
                {
                    "sys_id": k.sys_id,
                    "title": k.title,
                    "active": _flag(k.active),
                    "sys_updated_on": format_datetime(k.sys_updated_on),
                }
                for k in self.knowledge_bases.values()
            ]
        if table == KB_CATEGORY:
            return [
                {
                    "sys_id": c.sys_id,
                    "label": c.label,
                    "kb_knowledge_base": c.kb_knowledge_base,
                    "parent_id": c.parent_id or "",
                    "active": _flag(c.active),
                }
                for c in self.categories.values()
            ]
        if table == KB_BLOCK:
            return [
                {
                    "sys_id": b.sys_id,
                    "short_description": b.short_description,
                    "text": b.text,
                    "can_read_user_criteria": ",".join(b.can_read),
                    "cannot_read_user_criteria": ",".join(b.cannot_read),
                }
                for b in self.blocks.values()
            ]
        if table == USER_CRITERIA:
            return [
                {
                    "sys_id": c.sys_id,
                    "name": c.name,
                    "user": ",".join(c.users),
                    "group": ",".join(c.groups),
                    "role": ",".join(c.roles),
                    "company": ",".join(c.companies),
                    "department": ",".join(c.departments),
                    "match_all": _flag(c.match_all),
                    "advanced": _flag(c.script_result is not None),
                }
                for c in self.criteria.values()
            ]
        if table in (KB_CAN_READ, KB_CANNOT_READ):
            rows: list[Row] = []
            for kb in self.knowledge_bases.values():
                ids = kb.can_read if table == KB_CAN_READ else kb.cannot_read
                rows.extend(
                    {
                        "sys_id": f"{kb.sys_id[:16]}{criteria_id[:16]}",
                        "kb_knowledge_base": kb.sys_id,
                        "user_criteria": criteria_id,
                    }
                    for criteria_id in ids
                )
            return rows
        if table == SECURITY_ACL:
            return [
                {
                    "sys_id": acl.sys_id,
                    "name": f"{acl.table}.{acl.field}",
                    "operation": "read",
                    "type": "record",
                    "active": _flag(acl.active),
                    "sys_created_by": "system" if acl.oob else "admin",
                }
                for acl in self.field_acls.values()
            ]
        if table == SYS_DB_OBJECT:
            if self.settings.hide_table_hierarchy:
                return []
            return [
                {
                    "sys_id": table_sys_id(t.name),
                    "name": t.name,
                    "super_class": table_sys_id(t.super_class) if t.super_class else "",
                }
                for t in self.tables.values()
            ]
        if table == SYS_USER_ROLE:
            names = {role for u in self.users.values() for role in u.roles}
            return [{"sys_id": role_sys_id(n), "name": n} for n in sorted(names)]
        if table == SYS_USER_HAS_ROLE:
            # "role.name" stands in for the dot-walk that the instance does.
            return [
                {
                    "sys_id": f"{u.sys_id[:16]}{role_sys_id(role)[:16]}",
                    "user": u.sys_id,
                    "role": role_sys_id(role),
                    "role.name": role,
                    "state": "active",
                }
                for u in self.users.values()
                for role in u.roles
            ]
        if table == SYS_USER:
            return [
                {
                    "sys_id": u.sys_id,
                    "user_name": u.user_name,
                    "email": u.email,
                    "name": u.name,
                    "active": _flag(u.active),
                }
                for u in self.users.values()
            ]
        raise KeyError(table)

    def read_table(
        self,
        user: MockUser,
        table: str,
        query: ParsedQuery,
        offset: int,
        limit: int,
    ) -> TablePage:
        """Rows that match the query, cut to the page, then filtered by the
        user's access, as an instance filters each page after the query."""
        with self.lock:
            if self._admin_only(table) and not user.is_admin:
                raise TableNotReadable(table)
            for condition in query.conditions:
                if condition.value == CURRENT_USER_ID:
                    condition.value = user.sys_id
            matched = filter_and_sort(self._raw_rows(table), query)
            ids = sys_ids_in_query(query)
            if ids is not None:
                self.stats.id_batches.append(
                    IdBatch(user_name=user.user_name, table=table, size=len(ids))
                )
            take = limit
            if self.paging.max_rows_per_page is not None:
                take = min(take, self.paging.max_rows_per_page)
            page = matched[offset : offset + take]
            if offset in self.paging.empty_pages_at:
                page = []
            next_offset = offset + take if offset + take < len(matched) else None
            hidden = self._hidden_fields(user, table)
            visible: list[Row] = []
            for row in page:
                if not self._can_read_row(user, table, row["sys_id"]):
                    continue
                visible.append(
                    {
                        key: (
                            ""
                            if (key in hidden or "*" in hidden) and key != "sys_id"
                            else value
                        )
                        for key, value in row.items()
                    }
                )
            total_after_acl = sum(
                1 for row in matched if self._can_read_row(user, table, row["sys_id"])
            )
            self.stats.rows_by_user[user.user_name] += len(visible)
            return TablePage(
                rows=visible,
                total_before_acl=len(matched),
                total_after_acl=total_after_acl,
                next_offset=next_offset,
            )

    def read_row(self, user: MockUser, table: str, sys_id: str) -> Row | None:
        with self.lock:
            if self._admin_only(table) and not user.is_admin:
                raise TableNotReadable(table)
            rows = [row for row in self._raw_rows(table) if row["sys_id"] == sys_id]
            if not rows or not self._can_read_row(user, table, sys_id):
                return None
            hidden = self._hidden_fields(user, table)
            return {
                key: (
                    ""
                    if (key in hidden or "*" in hidden) and key != "sys_id"
                    else value
                )
                for key, value in rows[0].items()
            }

    # Control-plane edits

    def touch_article(self, article: MockArticle) -> None:
        article.sys_updated_on = max(
            now_utc(), article.sys_updated_on + timedelta(seconds=1)
        )
