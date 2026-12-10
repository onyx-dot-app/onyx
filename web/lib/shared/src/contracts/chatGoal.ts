export type GoalAction = "pause" | "resume" | "clear";

export interface ChecklistStep {
  step: string;
  status: "pending" | "in_progress" | "completed";
}

export interface ChatGoal {
  id: string;
  chat_session_id: string;
  origin_message_id: number;
  tip_message_id: number;
  objective: string;
  status:
    | "active"
    | "paused"
    | "blocked"
    | "budget_limited"
    | "complete"
    | "cleared";
  revision: number;
  token_budget: number;
  tokens_used: number;
  reason: string | null;
  evidence: string[];
  checklist?: {
    plan: ChecklistStep[];
    explanation?: string | null;
  } | null;
}
