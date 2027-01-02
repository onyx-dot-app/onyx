import { signsInAgain, waitsForSetup } from "@/lib/integrations/connect";
import type { MemberIntegration } from "@/lib/integrations/types";
import { needUnmet } from "@/lib/plugins/needs";
import { skillOrigin } from "@/lib/customize/sources";
import type { Skill } from "@/lib/skills/types";
import type { AgentUserState } from "@onyx-ai/shared/api";
import type { MinimalAgent } from "@/lib/agents/types";

/** The sections of a Customize tab, in order. */
export const PLACEMENT_SECTIONS = [
  "yours",
  "organization",
  "marketplaces",
  "onyx",
] as const;

/** Your skills (integrations, plugins); From your organization; From your
 * marketplaces; From Onyx. */
export type PlacementSection = (typeof PLACEMENT_SECTIONS)[number];

/** Who an item comes from, as its row line names it. */
export type PlacementSource =
  | { kind: "you" }
  | { kind: "organization" }
  /** A GitHub marketplace: `id` groups its rows, `name` and `personal`
   * title its group, and the row line names its repository. */
  | {
      kind: "marketplace";
      id: string;
      name: string;
      repository: string | null;
      personal: boolean;
    }
  | { kind: "sharedBy"; name: string }
  | { kind: "onyx" };

/** A state that the row line shows after the source, where it matters. */
type PlacementNote =
  | {
      kind:
        | "required"
        | "alwaysOn"
        | "off"
        | "shared"
        | "waitingForReview"
        | "hasErrors"
        | "signInExpired"
        | "notSignedIn"
        | "adminMustFinishSetup"
        /** Set up just for the user, from Onyx's catalog. */
        | "personal";
    }
  /** A plugin that is on but needs integrations the user has not connected. */
  | { kind: "needs"; names: string[] };

/** The one action a row offers the user. Enable and Connect show as a "+"
 * in the From sections; Reconnect and Finish setup are labeled buttons. */
type PlacementAction = "enable" | "connect" | "reconnect" | "finishSetup";

export interface Placement {
  section: PlacementSection;
  /** On and working for the user. In Your …, the rest is Not active. */
  active: boolean;
  /** The row waits on the user, so it sorts first in Your …. */
  needsYou: boolean;
  source: PlacementSource;
  notes: PlacementNote[];
  primary: PlacementAction | null;
  /** The user can turn it off for themself: Disable for a skill, plugin or
   * agent, Disconnect for an integration. */
  removable: boolean;
}

/** An item of a Customize tab, as the API returns it. */
type PlacementItem =
  | { kind: "skill"; skill: Skill }
  | { kind: "plugin"; skill: Skill }
  | { kind: "integration"; integration: MemberIntegration }
  /** `mine`: the user owns it. `state`: none when the user cannot add it.
   * `guest`: an anonymous user, who has no states and turns nothing on. */
  | {
      kind: "agent";
      agent: MinimalAgent;
      mine: boolean;
      state: AgentUserState | undefined;
      guest?: boolean;
    };

/** The organization's item, also for its owner: its library's, or a
 * company marketplace's. */
export function isOrganizationSource(source: PlacementSource): boolean {
  return (
    source.kind === "organization" ||
    (source.kind === "marketplace" && !source.personal)
  );
}

/** Who a skill or plugin comes from, as its row, page and facts name it. An
 * item in the organization's library is the organization's, also for its
 * owner; only a private upload is by the user. */
export function skillSource(skill: Skill): PlacementSource {
  const origin = skillOrigin(skill);
  if (origin.kind === "builtin") return { kind: "onyx" };
  if (origin.kind === "library") return { kind: "organization" };
  if (origin.kind === "marketplace")
    return {
      kind: "marketplace",
      id: origin.marketplace.id,
      name: origin.marketplace.name,
      repository: origin.marketplace.repository ?? null,
      personal: origin.marketplace.personal,
    };
  if (skill.user_permission === "OWNER") return { kind: "you" };
  return skill.owner
    ? { kind: "sharedBy", name: skill.owner.email }
    : { kind: "organization" };
}

function placeSkill(skill: Skill, isPlugin: boolean): Placement | null {
  if (!skill.member_visible) return null;
  const origin = skillOrigin(skill);
  if (origin.kind === "builtin")
    return skill.is_available === false
      ? null
      : {
          section: "yours",
          active: true,
          needsYou: false,
          source: { kind: "onyx" },
          notes: [{ kind: "alwaysOn" }],
          primary: null,
          removable: false,
        };
  const source = skillSource(skill);
  // Ownership, not the source line, keeps an author's item in Your …: an
  // org library item they published reads From your organization. Synced
  // marketplace items are not created by the user.
  const created =
    skill.user_permission === "OWNER" && source.kind !== "marketplace";
  const invalid = skill.is_valid === false;
  const unmet =
    isPlugin && skill.enabled
      ? (skill.plugin?.needs ?? []).filter(
          (need) => need.supported && needUnmet(need)
        )
      : [];
  const notes: PlacementNote[] = [
    ...(skill.required_for_user ? [{ kind: "required" as const }] : []),
    // The list carries no share details; a skill that is not personal is
    // shared with someone.
    ...(source.kind === "you" && !skill.is_personal
      ? [{ kind: "shared" as const }]
      : []),
    ...(created && !skill.enabled ? [{ kind: "off" as const }] : []),
    ...(created && skill.pending_version_number !== null
      ? [{ kind: "waitingForReview" as const }]
      : []),
    ...(invalid ? [{ kind: "hasErrors" as const }] : []),
    ...(unmet.length > 0
      ? [{ kind: "needs" as const, names: unmet.map((need) => need.name) }]
      : []),
  ];
  const needsYou = unmet.length > 0;
  if (skill.required_for_user || skill.enabled || created)
    return {
      section: "yours",
      active: (skill.required_for_user || skill.enabled) && !invalid,
      needsYou,
      source,
      notes,
      primary:
        !skill.required_for_user && !skill.enabled && skill.can_toggle
          ? "enable"
          : null,
      removable: skill.enabled && skill.can_toggle,
    };
  // Off for the user and not theirs to turn on: the organization turned it
  // off, unless its version has errors, which its page explains.
  if (!skill.can_toggle && !invalid) return null;
  return {
    // A marketplace's items wait in their own section, company and personal
    // marketplaces alike; the row names the marketplace.
    section: source.kind === "marketplace" ? "marketplaces" : "organization",
    active: false,
    needsYou: false,
    source,
    notes,
    primary: skill.can_toggle ? "enable" : null,
    removable: false,
  };
}

function placeIntegration(integration: MemberIntegration): Placement | null {
  const { access } = integration;
  if (integration.private_to_you) {
    // One the user connected from Onyx's catalog is Onyx's, set up just for
    // them; one they added is by them.
    const fromCatalog = integration.catalog_key !== null;
    const source: PlacementSource = fromCatalog
      ? { kind: "onyx" }
      : { kind: "you" };
    const scope: PlacementNote[] = fromCatalog ? [{ kind: "personal" }] : [];
    if (access.state === "connected")
      return {
        section: "yours",
        active: true,
        needsYou: false,
        source,
        notes: scope,
        primary: null,
        removable: true,
      };
    // With no sign-in there is nothing to finish: it works while it is on,
    // and Connect turns it on.
    if (integration.auth_mode === "none")
      return access.user_enabled
        ? {
            section: "yours",
            active: true,
            needsYou: false,
            source,
            notes: scope,
            primary: null,
            removable: true,
          }
        : {
            section: "yours",
            active: false,
            needsYou: false,
            source,
            notes: [...scope, { kind: "off" }],
            primary: "connect",
            removable: false,
          };
    const broken = signsInAgain(access);
    return {
      section: "yours",
      active: false,
      needsYou: true,
      source,
      notes: [...scope, { kind: broken ? "signInExpired" : "notSignedIn" }],
      primary: broken ? "reconnect" : "finishSetup",
      removable: false,
    };
  }
  const source: PlacementSource = { kind: "organization" };
  if (access.state === "connected")
    return {
      section: "yours",
      active: true,
      needsYou: false,
      source,
      notes: access.required ? [{ kind: "required" }] : [],
      primary: null,
      removable: !access.required,
    };
  if (access.state === "not_available") {
    // A setup the admin has not finished shows where the organization
    // requires the integration or the user had it before; else it is hidden,
    // as is one the user has no access to. Integrations have no On by
    // default level.
    return waitsForSetup(access) &&
      (access.required || access.user_choice === true)
      ? {
          section: "yours",
          active: false,
          needsYou: true,
          source,
          notes: [
            ...(access.required ? [{ kind: "required" as const }] : []),
            { kind: "adminMustFinishSetup" },
          ],
          primary: null,
          removable: false,
        }
      : null;
  }
  if (signsInAgain(access))
    return {
      section: "yours",
      active: false,
      needsYou: true,
      source,
      notes: [
        ...(access.required ? [{ kind: "required" as const }] : []),
        { kind: "signInExpired" },
      ],
      primary: "reconnect",
      removable: !access.required,
    };
  // Not connected, at any level: the user connects it from the
  // organization's section. Required still shows there.
  return {
    section: "organization",
    active: false,
    needsYou: false,
    source,
    notes: access.required ? [{ kind: "required" }] : [],
    primary: "connect",
    removable: false,
  };
}

/** An agent, placed as a plugin is. Your agents also holds the user's own
 * agents that are off. A guest sees each agent they can read in its From
 * section, with no action and no state. */
function placeAgent(
  agent: MinimalAgent,
  mine: boolean,
  state: AgentUserState | undefined,
  guest: boolean
): Placement | null {
  // The API blanks the email of an owner it hides from the user.
  const source: PlacementSource = mine
    ? { kind: "you" }
    : agent.owner?.email
      ? { kind: "sharedBy", name: agent.owner.email }
      : agent.owner || agent.owner_group
        ? { kind: "organization" }
        : { kind: "onyx" };
  if (guest)
    return {
      section: source.kind === "onyx" ? "onyx" : "organization",
      active: false,
      needsYou: false,
      source,
      notes: [],
      primary: null,
      removable: false,
    };
  if (!state && !mine) return null;
  const active = state?.active ?? false;
  const required = state?.installation_policy === "REQUIRED";
  const notes: PlacementNote[] = [
    ...(required ? [{ kind: "required" as const }] : []),
    ...(mine && (agent.is_public || agent.is_shared)
      ? [{ kind: "shared" as const }]
      : []),
    ...(mine && !active ? [{ kind: "off" as const }] : []),
  ];
  const section: PlacementSection =
    mine || active ? "yours" : source.kind === "onyx" ? "onyx" : "organization";
  return {
    section,
    active,
    needsYou: false,
    source,
    notes,
    primary: !active && state?.can_toggle ? "enable" : null,
    removable: active && !!state?.can_toggle,
  };
}

/** Where an item of a Customize tab shows, and how its row reads: its
 * section, whether it is active, its source and states, and the one action
 * the user takes on it. Null hides the item. Every item is in exactly one
 * section:
 * - Your …: what is on for the user (Required, On by default not opted out,
 *   or added), Onyx's built-ins, and what the user created, on or off; for
 *   integrations, what works or worked before something broke.
 * - From your organization: the organization library's items the user can
 *   add, shares the user has not added, and org integrations not connected.
 * - From your marketplaces: the items of the company's and the user's own
 *   marketplaces that the user has not enabled.
 * - From Onyx: what the user can add themself from Onyx. Catalog entries
 *   are not API items of a tab, so the Integrations tab places them there. */
export function placeItem(item: PlacementItem): Placement | null {
  if (item.kind === "agent")
    return placeAgent(item.agent, item.mine, item.state, !!item.guest);
  return item.kind === "integration"
    ? placeIntegration(item.integration)
    : placeSkill(item.skill, item.kind === "plugin");
}

/** Rows that need the user first, then active rows, then the rest; stable
 * within each. */
export function needsYouFirst<T>(
  rows: readonly T[],
  placementOf: (row: T) => Placement
): T[] {
  const rank = (row: T) => {
    const placement = placementOf(row);
    return placement.needsYou ? 0 : placement.active ? 1 : 2;
  };
  return [...rows].sort((a, b) => rank(a) - rank(b));
}

/** The place of a From Onyx catalog entry: Connect sets up the user's own
 * integration and signs in. */
export const FROM_ONYX_PLACEMENT: Placement = {
  section: "onyx",
  active: false,
  needsYou: false,
  source: { kind: "onyx" },
  notes: [],
  primary: "connect",
  removable: false,
};
