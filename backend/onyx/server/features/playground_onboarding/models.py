"""The playground's onboarding record: what the workspace creator answered and
which step they are on. One record per workspace."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from onyx.server.features.suggested_questions.models import UseCase


class OnboardingRole(StrEnum):
    HEAD_OF_IT_ENGINEERING_OR_KNOWLEDGE = "head_of_it_engineering_or_knowledge"
    MANAGER_OR_TEAM_LEAD = "manager_or_team_lead"
    INDIVIDUAL_CONTRIBUTOR = "individual_contributor"
    OTHER = "other"


class TeamSize(StrEnum):
    JUST_ME = "just_me"
    TWO_TO_TEN = "two_to_ten"
    ELEVEN_TO_FIFTY = "eleven_to_fifty"
    FIFTY_ONE_TO_TWO_HUNDRED = "fifty_one_to_two_hundred"
    MORE_THAN_TWO_HUNDRED = "more_than_two_hundred"


class OnboardingStep(StrEnum):
    ROLE = "role"
    TEAM_SIZE = "team_size"
    USE_CASE = "use_case"
    INDUSTRY = "industry"
    SOURCE = "source"
    INDEXING = "indexing"
    DONE = "done"


class CompanyInfo(BaseModel):
    """The company behind the creator's email, from the control plane."""

    company_name: str
    industry: str | None = None
    employee_count: int | None = None
    size: str | None = None


class PlaygroundOnboarding(BaseModel):
    owner_user_id: UUID
    role: OnboardingRole | None = None
    team_size: TeamSize | None = None
    use_case: UseCase | None = None
    # The creator's industry: the company's when they confirmed it, else their
    # pick from the list.
    industry: str | None = None
    # Whether the creator said the company found is theirs.
    company_confirmed: bool | None = None
    company: CompanyInfo | None = None
    lookup_done: bool = False
    step: OnboardingStep = OnboardingStep.ROLE
    source_skipped: bool = False
    # Set when the step first becomes DONE.
    completed_at: datetime | None = None
    # The creator hid the getting-started checklist for good.
    checklist_hidden: bool = False


class OnboardingUpdate(BaseModel):
    """The fields a PATCH sets. Fields left out or null keep their value."""

    role: OnboardingRole | None = None
    team_size: TeamSize | None = None
    use_case: UseCase | None = None
    industry: str | None = Field(default=None, max_length=100)
    company_confirmed: bool | None = None
    step: OnboardingStep | None = None
    source_skipped: bool | None = None
    checklist_hidden: bool | None = None


class ChecklistSteps(BaseModel):
    """Whether each getting-started step is done now."""

    source: bool
    question: bool
    file: bool
    agent: bool
    scheduled_task: bool
    invite: bool


class ChecklistStatus(BaseModel):
    steps: ChecklistSteps
    # The file step exists only while chat sandboxes are on.
    sandbox_available: bool
    # A connector is added but none has finished a first index yet.
    still_indexing: bool
