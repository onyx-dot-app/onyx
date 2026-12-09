import type {
  AgentIntegrationInput,
  AgentIntegrationLink,
} from "@/lib/agents/types";
import type {
  AgentCatalogIntegration,
  IntegrationAction,
  LinkValue,
  PolicyValue,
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
  actions: Record<string, LinkValue>;
  /** Arguments that the agent sets for its actions, in the order the user
   * added them. A new row has an empty `argument` until the user picks one. */
  argument_overrides: ArgumentOverrideDraft[];
}

/** One tool argument override: the agent sets `argument` of the action to
 * `value`, a template with `{{header.Name}}` placeholders. */
export interface ArgumentOverrideDraft {
  action: string;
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
          action,
          argument,
          value,
        }))
    ),
  };
}

/** Integration drafts read back from a saved form draft. A draft saved
 * before tool argument overrides has no `argument_overrides`. */
export function restoreIntegrationDrafts(
  drafts: (Omit<AgentIntegrationDraft, "argument_overrides"> &
    Partial<Pick<AgentIntegrationDraft, "argument_overrides">>)[]
): AgentIntegrationDraft[] {
  return drafts.map((draft) => ({
    ...draft,
    argument_overrides: draft.argument_overrides ?? [],
  }));
}

/** The overrides as the API stores them: action key, then argument name.
 * Rows with no argument are left out. */
function overridesByAction(
  rows: ArgumentOverrideDraft[]
): Record<string, Record<string, string>> {
  // Maps, not object literals: a key can name an Object member.
  const byAction = new Map<string, Map<string, string>>();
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

export function toIntegrationInput(
  draft: AgentIntegrationDraft
): AgentIntegrationInput {
  const overrides = overridesByAction(draft.argument_overrides);
  return {
    integration_id: draft.integration_id,
    action_settings: {
      ...(draft.default !== "inherit" && { default: draft.default }),
      ...(Object.keys(draft.actions).length > 0 && { actions: draft.actions }),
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

/** The action's own setting in the draft, if any. An action key can name an
 * Object member, such as `constructor`. */
export function ownSetting(
  draft: AgentIntegrationDraft,
  key: string
): LinkValue | undefined {
  return Object.hasOwn(draft.actions, key) ? draft.actions[key] : undefined;
}

type LockReason = "adminBlocked" | "alwaysAsks" | "adminFinal";

/** Why the agent cannot set Allow on the action, or null when it can. A
 * locked action takes Auto only when Auto is not less strict than the
 * admin value (`canSetAuto`). */
export function lockReason(
  integration: AgentCatalogIntegration,
  action: IntegrationAction
): LockReason | null {
  if (action.effective_admin_policy === "blocked") return "adminBlocked";
  if (action.always_asks) return "alwaysAsks";
  if (!integration.users_can_save_always_allow) return "adminFinal";
  return null;
}

/** Whether an agent's Auto applies to the action. */
export function canSetAuto(
  integration: AgentCatalogIntegration,
  action: IntegrationAction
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
  policy: PolicyValue;
  source: SettingSource;
}

/** The value that applies to the action for this agent, before the saved
 * choice of a user. Follows the backend policy order. */
export function effectiveSetting(
  integration: AgentCatalogIntegration,
  action: IntegrationAction,
  draft: AgentIntegrationDraft
): EffectiveSetting {
  const own = ownSetting(draft, action.key);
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
