import type { SkillMarketplace } from "@/lib/marketplaces/types";
import type { BuiltinSkill, CustomSkill } from "@/lib/skills/types";

export function builtinFixture(over: Partial<BuiltinSkill> = {}): BuiltinSkill {
  return {
    source: "builtin",
    id: "builtin-1",
    name: "pptx",
    description: "Build PowerPoint decks.",
    is_available: true,
    unavailable_reason: null,
    is_valid: true,
    is_personal: false,
    enabled: true,
    can_toggle: false,
    installation_policy: "AVAILABLE",
    default_installation_policy: "AVAILABLE",
    can_delete: false,
    required_for_user: false,
    author_user_id: null,
    author_email: null,
    owner: null,
    ownership_vacant: false,
    created_at: null,
    updated_at: null,
    user_shares: [],
    group_shares: [],
    group_summaries: [],
    public_permission: null,
    user_permission: "VIEWER",
    member_visible: true,
    current_version_id: null,
    current_version_number: null,
    published_version_number: null,
    pending_version_number: null,
    denied_review: null,
    publish_action: null,
    kind: "skill",
    available_count: 0,
    needed_count: 0,
    integration_ids: [],
    plugin: null,
    marketplace: ONYX_MARKETPLACE,
    content_locked: false,
    ...over,
  };
}

export function customFixture(over: Partial<CustomSkill> = {}): CustomSkill {
  return {
    source: "custom",
    id: "custom-1",
    name: "report-writer",
    description: "Draft a structured report from notes.",
    is_available: null,
    unavailable_reason: null,
    is_valid: true,
    is_personal: false,
    enabled: true,
    can_toggle: true,
    installation_policy: "AVAILABLE",
    default_installation_policy: "AVAILABLE",
    can_delete: true,
    required_for_user: false,
    author_user_id: null,
    author_email: null,
    owner: null,
    ownership_vacant: true,
    created_at: null,
    updated_at: null,
    user_shares: [],
    group_shares: [],
    group_summaries: [],
    public_permission: "VIEWER",
    user_permission: "VIEWER",
    member_visible: true,
    current_version_id: null,
    current_version_number: null,
    published_version_number: null,
    pending_version_number: null,
    denied_review: null,
    publish_action: "publish",
    kind: "skill",
    available_count: 0,
    needed_count: 0,
    integration_ids: [],
    plugin: null,
    marketplace: null,
    content_locked: false,
    ...over,
  };
}

/** The Organization library, as `GET /api/plugins` names it. */
/** The marketplace of every built-in. */
export const ONYX_MARKETPLACE: SkillMarketplace = {
  id: "onyx",
  name: "Onyx",
  kind: "onyx",
  repository: null,
  personal: false,
};

export const ORGANIZATION_LIBRARY: SkillMarketplace = {
  id: "00000000-0000-4000-8000-00000000011b",
  name: "Organization library",
  kind: "organization_library",
  repository: null,
  personal: false,
};

/** A user's uploads ("My uploads"), where an uploaded or created skill
 * lives until it is published. */
export function userUploads(ownerId: string): SkillMarketplace {
  return {
    id: `uploads-${ownerId}`,
    name: "My uploads",
    kind: "user_uploads",
    repository: null,
    personal: false,
  };
}

/** A GitHub marketplace: a company one, or a personal one of its owner. */
export function githubMarketplace(
  over: Partial<SkillMarketplace> = {}
): SkillMarketplace {
  return {
    id: "m-company",
    name: "acme/plugins",
    kind: "github",
    repository: "acme/plugins",
    personal: false,
    ...over,
  };
}
