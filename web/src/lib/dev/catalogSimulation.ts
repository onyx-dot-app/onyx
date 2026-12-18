import type {
  PluginActivityEvent,
  SkillVersionResponse,
  WorkspaceSeedState,
} from "@onyx-ai/shared/api";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { Skill, SkillEditableDetail } from "@/lib/skills/types";

import { skills } from "./catalogExamples";

// Marketplace copies have the same name, but only the original owns this command.
const incidentReviewId = skills.find(
  (row) => row.name === "incident-review"
)?.id;

interface Catalog {
  skills: Skill[];
  plugins: Skill[];
  integrations: MemberIntegration[];
}

function review(skill: Skill, state: string): Skill {
  const version = skill.current_version_number;
  if (!version) return skill;
  const restricted = state === "Restricted";
  const published = state === "Published";
  return {
    ...skill,
    is_personal: !published,
    public_permission: published ? "VIEWER" : null,
    user_permission: restricted ? "VIEWER" : "OWNER",
    content_locked: restricted,
    publish_action: restricted || published ? "off" : "review",
    published_version_number: published ? version : null,
    pending_version_number: state === "Pending review" ? version : null,
    denied_review:
      state === "Changes requested"
        ? {
            version_number: version,
            reason: "Include a worked example before publishing.",
          }
        : null,
  };
}

function installation(skill: Skill, state: string): Skill {
  return {
    ...skill,
    enabled: state === "Installed",
    can_toggle: state === "Installed" || state === "Available",
    unavailable_reason:
      state === "Restricted"
        ? "Installation is restricted."
        : skill.unavailable_reason,
  };
}

function connection(item: MemberIntegration, state: string): MemberIntegration {
  const restricted = state === "Restricted";
  const connected = state === "Connected";
  const reason = restricted
    ? "no_access"
    : connected
      ? null
      : "sign_in_expired";
  return {
    ...item,
    status: {
      ...item.status,
      state: restricted
        ? "not_set_up"
        : connected
          ? "connected"
          : "needs_reconnect",
      reason,
    },
    access: {
      ...item.access,
      state: restricted
        ? "not_available"
        : connected
          ? "connected"
          : "not_connected",
      reason,
      required: !restricted,
      user_enabled: !restricted,
      installation_policy: restricted ? "NOT_AVAILABLE" : "REQUIRED",
    },
  };
}

function withConnection(skill: Skill, item: MemberIntegration): Skill {
  if (!skill.plugin || !skill.integration_ids.includes(item.id)) return skill;
  const needs = skill.plugin.needs.map((need) =>
    need.integration_id === item.id
      ? { ...need, state: item.access.state, reason: item.access.reason }
      : need
  );
  return {
    ...skill,
    plugin: { ...skill.plugin, needs },
    available_count: needs.filter((need) => need.state === "connected").length,
  };
}

export function recordedCatalog(
  catalog: Catalog,
  workspace: WorkspaceSeedState | undefined
): Catalog {
  if (!workspace) return catalog;
  const state = (scope: keyof Catalog, id: string) =>
    workspace.records.find((row) => row.id === id && row.scope === scope)
      ?.state;
  const request = state("skills", "review");
  const plugin = state("plugins", "plugin");
  const auth = state("integrations", "connection");
  const integrations = catalog.integrations.map((item) =>
    auth && item.name === "Field notes" ? connection(item, auth) : item
  );
  const linked =
    auth && integrations.find((item) => item.name === "Field notes");
  return {
    integrations,
    skills: catalog.skills.map((skill) =>
      request && skill.name === "release-notes" ? review(skill, request) : skill
    ),
    plugins: catalog.plugins.map((skill) => {
      const row =
        plugin && skill.id === incidentReviewId
          ? installation(skill, plugin)
          : skill;
      return linked ? withConnection(row, linked) : row;
    }),
  };
}

export function hasExampleContent(
  skill: Skill | undefined
): skill is SkillEditableDetail {
  return (
    skill?.source === "custom" &&
    "instructions_markdown" in skill &&
    typeof skill.instructions_markdown === "string" &&
    "files" in skill &&
    Array.isArray(skill.files)
  );
}

function previousVersionId(version: string) {
  return version.replace("dev-version-", "dev-version-1000");
}

export function catalogHistory(skill: Skill) {
  const {
    current_version_id: version,
    current_version_number: number,
    updated_at: at,
    author_email: by_email,
  } = skill;
  if (!version || !number || !at) return { versions: [], events: [] };
  const previousId = previousVersionId(version);
  const versions: SkillVersionResponse[] = [version, previousId].map(
    (id, index) => ({
      id,
      version_number: number - index,
      created_at: index ? (skill.created_at ?? at) : at,
      created_by_email: by_email,
      is_current: !index,
      user_runs: !index && skill.enabled,
      review_status:
        skill.published_version_number === number - index
          ? "published"
          : skill.denied_review?.version_number === number - index
            ? "denied"
            : skill.pending_version_number === number - index
              ? "pending"
              : "draft",
      manifest_version: skill.plugin?.manifest
        ? index
          ? "1.0.0"
          : skill.plugin.manifest.version
        : null,
    })
  );
  const saved = { at, version_number: number, by_email };
  const events: PluginActivityEvent[] = [
    { ...saved, id: version, kind: "version_saved" },
    {
      id: previousId,
      at: skill.created_at ?? at,
      version_number: number - 1,
      by_email,
      kind: "version_saved",
    },
  ];
  if (
    skill.pending_version_number ||
    skill.denied_review ||
    skill.published_version_number
  )
    events.unshift({
      ...saved,
      id: version + "-request",
      kind: "review_requested",
    });
  if (skill.denied_review || skill.published_version_number)
    events.unshift({
      ...saved,
      id: version + "-decision",
      kind: skill.denied_review ? "denied" : "approved",
      by_email: "reviewer@example.invalid",
      reason: skill.denied_review?.reason,
    });
  return { versions, events };
}
