export type OnboardingRole =
  | "head_of_it_engineering_or_knowledge"
  | "manager_or_team_lead"
  | "individual_contributor"
  | "other";

export type TeamSize =
  | "just_me"
  | "two_to_ten"
  | "eleven_to_fifty"
  | "fifty_one_to_two_hundred"
  | "more_than_two_hundred";

export type UseCase = "hr" | "engineering" | "support" | "sales" | "other";

/** The industries the creator can pick when no company is confirmed. */
export type Industry =
  | "software"
  | "financial_services"
  | "healthcare"
  | "manufacturing"
  | "retail"
  | "education"
  | "professional_services"
  | "other";

export type OnboardingStep =
  | "role"
  | "team_size"
  | "use_case"
  | "industry"
  | "source"
  | "indexing"
  | "done";

export interface CompanyInfo {
  company_name: string;
  industry: string | null;
  employee_count: number | null;
  size: string | null;
}

/** The workspace creator's onboarding, one per playground workspace. */
export interface PlaygroundOnboarding {
  owner_user_id: string;
  role: OnboardingRole | null;
  team_size: TeamSize | null;
  use_case: UseCase | null;
  industry: string | null;
  company_confirmed: boolean | null;
  company: CompanyInfo | null;
  lookup_done: boolean;
  step: OnboardingStep;
  source_skipped: boolean;
  completed_at: string | null;
  /** The creator hid the getting-started checklist for good. */
  checklist_hidden: boolean;
}

/** A PATCH: the fields it sets. Fields left out keep their value. */
export type OnboardingUpdate = Partial<
  Pick<
    PlaygroundOnboarding,
    | "role"
    | "team_size"
    | "use_case"
    | "industry"
    | "company_confirmed"
    | "step"
    | "source_skipped"
    | "checklist_hidden"
  >
>;

/** Whether each getting-started step is done now. */
export interface ChecklistSteps {
  source: boolean;
  question: boolean;
  file: boolean;
  agent: boolean;
  scheduled_task: boolean;
  invite: boolean;
}

/** The getting-started checklist of the workspace creator. */
export interface ChecklistStatus {
  steps: ChecklistSteps;
  /** The file step exists only while chat sandboxes are on. */
  sandbox_available: boolean;
  /** A connector is added but none has finished a first index yet. */
  still_indexing: boolean;
}
