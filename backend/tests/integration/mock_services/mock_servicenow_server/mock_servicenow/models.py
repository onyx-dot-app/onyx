"""The mock instance's records and control-route bodies."""

from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field

ADMIN_ROLE = "admin"


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


class MockUser(BaseModel):
    user_name: str
    sys_id: str
    email: str = ""
    name: str = ""
    # Basic auth only. None: the user cannot sign in with a password.
    password: str | None = None
    roles: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    company: str | None = None
    department: str | None = None
    # "Web service access only": no sign-in through the browser flow.
    web_service_only: bool = False
    active: bool = True

    @property
    def is_admin(self) -> bool:
        return ADMIN_ROLE in self.roles


class MockUserCriteria(BaseModel):
    sys_id: str
    name: str = ""
    users: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    companies: list[str] = Field(default_factory=list)
    departments: list[str] = Field(default_factory=list)
    match_all: bool = False
    # Stands in for an advanced script: user_name -> the script's answer.
    script_result: dict[str, bool] | None = None


class MockKnowledgeBase(BaseModel):
    sys_id: str
    title: str
    active: bool = True
    can_read: list[str] = Field(default_factory=list)
    cannot_read: list[str] = Field(default_factory=list)
    sys_updated_on: datetime = Field(default_factory=now_utc)


class MockCategory(BaseModel):
    sys_id: str
    label: str
    kb_knowledge_base: str
    # The parent category's sys_id. None: a top-level category.
    parent_id: str | None = None
    active: bool = True


class ArticleState(str, Enum):
    DRAFT = "draft"
    REVIEW = "review"
    PUBLISHED = "published"
    PENDING_RETIREMENT = "pending_retirement"
    RETIRED = "retired"
    OUTDATED = "outdated"


class MockArticle(BaseModel):
    sys_id: str
    number: str
    kb_knowledge_base: str
    kb_category: str | None = None
    short_description: str = ""
    text: str = ""
    workflow_state: ArticleState = ArticleState.PUBLISHED
    active: bool = True
    # A date, "YYYY-MM-DD". None: no end of validity.
    valid_to: str | None = None
    author: str | None = None
    can_read_user_criteria: list[str] = Field(default_factory=list)
    cannot_read_user_criteria: list[str] = Field(default_factory=list)
    sys_created_on: datetime = Field(default_factory=now_utc)
    sys_updated_on: datetime = Field(default_factory=now_utc)


class MockBlock(BaseModel):
    sys_id: str
    short_description: str = ""
    text: str = ""
    can_read: list[str] = Field(default_factory=list)
    cannot_read: list[str] = Field(default_factory=list)


class MockFieldAcl(BaseModel):
    """A read ACL on one field (or `*`) of a table. A user with none of the
    roles reads the field as an empty string."""

    sys_id: str
    table: str
    field: str
    roles: list[str] = Field(default_factory=list)
    active: bool = True
    # False marks an ACL that a customer added.
    oob: bool = False


class MockTable(BaseModel):
    """A row of sys_db_object: a table and the table it extends."""

    name: str
    super_class: str | None = None


class InstanceSettings(BaseModel):
    # False copies an instance whose kb_knowledge read ACL does not evaluate
    # user criteria: the Table API then returns every article.
    table_api_applies_user_criteria: bool = True
    # glide.knowman.blockaccesswithnousercriteria
    block_access_with_no_user_criteria: bool = False
    # X-Total-Count counts the rows before the ACL filter.
    total_count_before_acl: bool = True
    # glide.oauth.inbound.client.credential.grant_type.enabled
    client_credentials_enabled: bool = True
    # True: sys_db_object answers no row, as for a credential that cannot
    # read the table hierarchy.
    hide_table_hierarchy: bool = False
    # True: every user reads sys_security_acl, as with an instance that
    # grants the table to a non-admin role.
    acl_table_open_to_all: bool = False


class OAuthClient(BaseModel):
    client_id: str
    client_secret: str
    redirect_uris: list[str] = Field(default_factory=list)
    pkce_required: bool = False
    rotate_refresh_tokens: bool = False
    access_ttl_s: int = 1799
    refresh_ttl_s: int = 100 * 24 * 3600
    # The user that a client credentials token acts as.
    run_as_user: str | None = None


class Seed(BaseModel):
    users: list[MockUser] = Field(default_factory=list)
    criteria: list[MockUserCriteria] = Field(default_factory=list)
    knowledge_bases: list[MockKnowledgeBase] = Field(default_factory=list)
    categories: list[MockCategory] = Field(default_factory=list)
    articles: list[MockArticle] = Field(default_factory=list)
    blocks: list[MockBlock] = Field(default_factory=list)
    field_acls: list[MockFieldAcl] = Field(default_factory=list)
    # Tables in addition to the supported ones, for example a table that
    # extends kb_knowledge.
    tables: list[MockTable] = Field(default_factory=list)
    oauth_clients: list[OAuthClient] = Field(default_factory=list)
    settings: InstanceSettings = Field(default_factory=InstanceSettings)


class GenerateRequest(BaseModel):
    """A deterministic corpus: the same values give the same records."""

    seed: int = 0
    knowledge_bases: int = 3
    categories_per_kb: int = 3
    articles: int = 100
    users: int = 10
    groups: int = 3
    # Share of knowledge bases and articles that get can_read criteria.
    restricted_share: float = 0.3


class ArticlePatch(BaseModel):
    kb_knowledge_base: str | None = None
    kb_category: str | None = None
    short_description: str | None = None
    text: str | None = None
    workflow_state: ArticleState | None = None
    active: bool | None = None
    valid_to: str | None = None
    can_read_user_criteria: list[str] | None = None
    cannot_read_user_criteria: list[str] | None = None


class UserPatch(BaseModel):
    roles: list[str] | None = None
    groups: list[str] | None = None
    company: str | None = None
    department: str | None = None
    web_service_only: bool | None = None
    active: bool | None = None


class CriteriaPatch(BaseModel):
    users: list[str] | None = None
    groups: list[str] | None = None
    roles: list[str] | None = None
    companies: list[str] | None = None
    departments: list[str] | None = None
    match_all: bool | None = None
    script_result: dict[str, bool] | None = None


class KnowledgeBasePatch(BaseModel):
    title: str | None = None
    active: bool | None = None
    can_read: list[str] | None = None
    cannot_read: list[str] | None = None


class SettingsPatch(BaseModel):
    table_api_applies_user_criteria: bool | None = None
    block_access_with_no_user_criteria: bool | None = None
    total_count_before_acl: bool | None = None
    client_credentials_enabled: bool | None = None


class TokenRegistration(BaseModel):
    user_name: str
    access_token: str
    expires_in: int = 24 * 3600


class NextUserRequest(BaseModel):
    # None clears it: the sign-in shows the login form again.
    user_name: str | None


class FaultMatch(BaseModel):
    path_prefix: str | None = None
    table: str | None = None
    token: str | None = None
    user_name: str | None = None
    query_contains: str | None = None


class FaultResponse(BaseModel):
    status: int
    headers: dict[str, str] = Field(default_factory=dict)
    body: dict[str, object] | None = None


class FaultRule(BaseModel):
    match: FaultMatch = Field(default_factory=FaultMatch)
    # None: only the delay, then the normal answer.
    response: FaultResponse | None = None
    delay_s: float = 0.0
    # How many requests the rule hits. None: until the rules are cleared.
    count: int | None = None


class PagingSettings(BaseModel):
    # Cap the rows a page takes from the table, before the ACL filter.
    max_rows_per_page: int | None = None
    # Offsets whose page comes back empty, with a next link.
    empty_pages_at: list[int] = Field(default_factory=list)
