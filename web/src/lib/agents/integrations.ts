import type {
  AgentIntegrationInput,
  AgentIntegrationLink,
} from "@/lib/agents/types";
import type {
  AgentCatalogIntegration,
  IntegrationActionView,
  LinkValue,
  EffectivePolicy,
} from "@/lib/integrations/types";
import { stricterPolicy } from "@/lib/integrations/utils";

/** One integration of the agent editor form. `actions` holds the actions with a
 * setting of their own; an action with no entry uses `default`. An entry of
 * `inherit` is not the same as no entry: a migrated agent has a `blocked`
 * default with `inherit` for the tools it used. */
export interface AgentIntegrationDraft {
  integration_id: number;
  integration_name: string;
  default: LinkValue;
  /** By action id. */
  actions: Record<number, LinkValue>;
  /** Arguments that the agent sets for its actions, in the order the user
   * added them. A new row has an empty `argument` until the user picks one. */
  argument_overrides: ArgumentOverrideDraft[];
}

/** One tool argument override: the agent sets `argument` of the action
 * (by id) to `value`, a template with `{{header.Name}}` placeholders. */
export interface ArgumentOverrideDraft {
  action: number;
  argument: string;
  value: string;
}

export function draftFromLink(
  link: AgentIntegrationLink
): AgentIntegrationDraft {
  const overrides = link.action_settings.argument_overrides ?? {};
  return {
    integration_id: link.integration_id,
    integration_name: link.integration_name,
    default: link.action_settings.default ?? "inherit",
    actions: { ...link.action_settings.actions },
    argument_overrides: Object.entries(overrides).flatMap(
      ([action, argumentValues]) =>
        Object.entries(argumentValues).map(([argument, value]) => ({
          action: Number(action),
          argument,
          value,
        }))
    ),
  };
}

/** Integration drafts read back from a saved form draft. A draft saved
 * before tool argument overrides has no `argument_overrides`. A draft saved
 * when settings named actions by key has keys that the server refuses, so
 * those settings go. */
export function restoreIntegrationDrafts(
  drafts: (Omit<AgentIntegrationDraft, "argument_overrides"> &
    Partial<Pick<AgentIntegrationDraft, "argument_overrides">>)[]
): AgentIntegrationDraft[] {
  return drafts.map((draft) => ({
    ...draft,
    actions: Object.fromEntries(
      Object.entries(draft.actions).filter(([id]) =>
        Number.isInteger(Number(id))
      )
    ),
    argument_overrides: (draft.argument_overrides ?? []).filter(
      (row) => typeof row.action === "number"
    ),
  }));
}

/** The overrides as the API stores them: action id, then argument name.
 * Rows with no argument are left out. */
function overridesByAction(
  rows: ArgumentOverrideDraft[]
): Record<number, Record<string, string>> {
  // Maps, not object literals: an argument name can name an Object member.
  const byAction = new Map<number, Map<string, string>>();
  for (const row of rows) {
    if (!row.argument.trim()) continue;
    const argumentValues =
      byAction.get(row.action) ?? new Map<string, string>();
    argumentValues.set(row.argument, row.value);
    byAction.set(row.action, argumentValues);
  }
  return Object.fromEntries(
    [...byAction].map(([action, argumentValues]) => [
      action,
      Object.fromEntries(argumentValues),
    ])
  );
}

/** The save input of a draft. With the integration of the agent catalog,
 * settings of actions that the integration no longer has go: an admin
 * refresh can delete an action that a draft or a saved form still names,
 * and the server refuses an unknown action. */
export function toIntegrationInput(
  draft: AgentIntegrationDraft,
  integration: Pick<AgentCatalogIntegration, "actions"> | undefined
): AgentIntegrationInput {
  const known = integration
    ? new Set(integration.actions.map((action) => action.id))
    : null;
  const actions = Object.fromEntries(
    Object.entries(draft.actions).filter(
      ([id]) => known === null || known.has(Number(id))
    )
  );
  const overrides = overridesByAction(
    draft.argument_overrides.filter(
      (row) => known === null || known.has(row.action)
    )
  );
  return {
    integration_id: draft.integration_id,
    action_settings: {
      ...(draft.default !== "inherit" && { default: draft.default }),
      ...(Object.keys(actions).length > 0 && { actions }),
      ...(Object.keys(overrides).length > 0 && {
        argument_overrides: overrides,
      }),
    },
  };
}

// Mirrors backend/onyx/tools/argument_overrides.py. A header name is an HTTP
// token (RFC 9110).
const HEADER_PLACEHOLDER =
  /^\{\{\s*header\.[A-Za-z0-9!#$%&'*+.^_`|~-]+\s*\}\}$/;
const ANY_PLACEHOLDER = /\{\{[\s\S]*?\}\}/g;

export type ArgumentOverrideError = "argumentRequired" | "invalidPlaceholder";

/** Why the server would refuse the override, or null when it is valid. */
export function argumentOverrideError(
  row: ArgumentOverrideDraft
): ArgumentOverrideError | null {
  if (!row.argument.trim()) return "argumentRequired";
  const placeholders = row.value.match(ANY_PLACEHOLDER) ?? [];
  if (placeholders.some((placeholder) => !HEADER_PLACEHOLDER.test(placeholder)))
    return "invalidPlaceholder";
  return null;
}

export function hasArgumentOverrideErrors(
  drafts: AgentIntegrationDraft[]
): boolean {
  return drafts.some((draft) =>
    draft.argument_overrides.some((row) => argumentOverrideError(row) !== null)
  );
}

type LockReason = "adminBlocked" | "alwaysAsks" | "adminFinal";

/** Why the agent cannot set Allow on the action, or null when it can. A
 * locked action takes Auto only when Auto is not less strict than the
 * admin value (`canSetAuto`). */
export function lockReason(
  integration: AgentCatalogIntegration,
  action: IntegrationActionView
): LockReason | null {
  if (action.effective_admin_policy === "blocked") return "adminBlocked";
  if (action.always_asks) return "alwaysAsks";
  if (!integration.users_can_save_always_allow) return "adminFinal";
  return null;
}

/** Whether an agent's Auto applies to the action. */
export function canSetAuto(
  integration: AgentCatalogIntegration,
  action: IntegrationActionView
): boolean {
  const lock = lockReason(integration, action);
  return (
    lock === null ||
    (lock === "adminFinal" &&
      stricterPolicy(action.effective_admin_policy, "auto") === "auto")
  );
}

type SettingSource = "integration" | "agentDefault" | "agent";

export interface EffectiveSetting {
  policy: EffectivePolicy;
  source: SettingSource;
}

/** The value that applies to the action for this agent, before the saved
 * choice of a user. Follows the backend policy order. */
export function effectiveSetting(
  integration: AgentCatalogIntegration,
  action: IntegrationActionView,
  draft: AgentIntegrationDraft
): EffectiveSetting {
  const own = draft.actions[action.id];
  const link = own ?? draft.default;
  const source: SettingSource = own ? "agent" : "agentDefault";
  const admin = action.effective_admin_policy;
  const fromIntegration: EffectiveSetting = {
    policy: admin,
    source: "integration",
  };
  switch (link) {
    case "inherit":
      return fromIntegration;
    case "blocked":
      return { policy: "blocked", source };
    case "ask":
      return admin === "blocked" ? fromIntegration : { policy: "ask", source };
    case "auto":
      return canSetAuto(integration, action)
        ? { policy: "auto", source }
        : fromIntegration;
    case "allow":
      return lockReason(integration, action)
        ? fromIntegration
        : { policy: "allow", source };
  }
}
