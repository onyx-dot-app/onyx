/**
 * Skills API response shapes; mirrors
 * `backend/onyx/server/features/skill/models.py`.
 */

import type { SkillMarketplace } from "@/lib/marketplaces/types";
import type { PluginDetail } from "@/lib/plugins/types";

export type SkillInstallationPolicy =
  | "AVAILABLE"
  | "DEFAULT"
  | "REQUIRED"
  | "NOT_AVAILABLE";

/** The Organization library default cannot be REQUIRED. */
export type OrganizationLibraryDefaultPolicy = Exclude<
  SkillInstallationPolicy,
  "REQUIRED"
>;

export interface OrganizationLibraryDefaultAccess {
  installation_policy: OrganizationLibraryDefaultPolicy;
}

export type SkillSource = "builtin" | "custom";
export type SkillAccessLevel = "OWNER" | "EDITOR" | "VIEWER";
export type SkillSharePermission = "EDITOR" | "VIEWER";

export interface SkillUserShare {
  user: {
    id: string;
    email: string;
  };
  permission: SkillSharePermission;
}

export interface SkillGroupShare {
  group_id: number;
  group_name: string;
  permission: SkillSharePermission;
}

/** One group row of a skill: a share, a group install setting, or both. */
export interface SkillGroupSummary {
  group_id: number;
  group_name: string;
  /** Null for a row that holds only a setting. */
  permission: SkillSharePermission | null;
  /** Null: the group uses the organization setting. */
  installation_policy: SkillInstallationPolicy | null;
}

export interface SkillNameInUse {
  /** The display name that clashes. */
  name: string;
  /** The plugin that keeps the name. */
  used_by_plugin: string;
  /** That plugin's source: its marketplace, or the sharer's email. */
  used_by_source: string;
}

export interface Skill {
  source: SkillSource;
  id: string;
  name: string;
  description: string;

  is_available: boolean | null;
  unavailable_reason: string | null;
  is_valid: boolean | null;

  /** True for private personal skills: not public, no direct/group shares. */
  is_personal: boolean;
  enabled: boolean;
  can_toggle: boolean;
  /** The skill's own Organization setting. Null: Default access applies. */
  installation_policy: SkillInstallationPolicy | null;
  /** The Default access that applies when the skill has no own setting. */
  default_installation_policy: SkillInstallationPolicy | null;
  /** The caller can delete the skill. A published skill or one required for
   * anyone needs an organization-wide skill manager. */
  can_delete: boolean;
  /** The setting for the current user is REQUIRED, from the company setting
   * or one of their groups. */
  required_for_user: boolean;
  author_user_id: string | null;
  author_email: string | null;
  owner: {
    id: string;
    email: string;
  } | null;
  ownership_vacant: boolean;
  created_at: string | null;
  updated_at: string | null;
  user_shares: SkillUserShare[];
  group_shares: SkillGroupShare[];
  /** The group rows the caller may see; empty for other members. */
  group_summaries: SkillGroupSummary[];
  public_permission: SkillSharePermission | null;
  user_permission: SkillAccessLevel | null;
  /** False for a skill an organization-wide manager sees only through that
   * permission. The member lists leave it out. */
  member_visible: boolean;
  /** Set when a skill of the plugin does not load: another plugin's skill
   * keeps that name. */
  name_in_use: SkillNameInUse | null;
  /** Newest plugin version of a custom skill. Edits send it back as
   * `base_version_id`, so a save over a newer version gets a 409. */
  current_version_id: string | null;
  current_version_number: number | null;
  /** The version the organization runs. Null while the skill is private. */
  published_version_number: number | null;
  /** The version that waits for an admin's review. */
  pending_version_number: number | null;
  kind: "skill" | "plugin";
  available_count: number;
  needed_count: number;
  integration_ids: number[];
  plugin: PluginDetail | null;
  marketplace: SkillMarketplace | null;
  content_locked: boolean;
}

export type BuiltinSkill = Skill & {
  source: "builtin";
  is_available: boolean;
};

export type CustomSkill = Skill & {
  source: "custom";
};

/** A skill that chat agents get: a custom skill at the version the user runs, or a built-in. */
export interface ChatSkill {
  /** The display name: `plugin:skill`, `onyx:pptx`, a bare standalone name,
   * or one of these with a source prefix when two sources share a name. */
  name: string;
  /** The source's display name. Set only when the name starts with a source
   * prefix. */
  source: string | null;
  description: string;
  /** `metadata.short-description` in the SKILL.md frontmatter. */
  short_description: string | null;
  version_id: string;
  /** Set for a built-in, which needs the turn's sandbox tools. */
  built_in_skill_id: string | null;
  /** The plugin of a custom skill. Null for a built-in. */
  plugin_id: string | null;
}

export interface SkillsList {
  builtins: Skill[];
  customs: Skill[];
}

export interface SkillPreview {
  source: SkillSource;
  id: string;
  name: string;
  description: string;
  author_email: string | null;
  instructions_markdown: string;
  /** The supporting files of the version the user runs; empty for a built-in. */
  files: SkillBundleFile[];
}

export type SkillEditableDetail = CustomSkill & {
  instructions_markdown: string;
  files: SkillBundleFile[];
};

export type SkillVersionReviewStatus = "draft" | "pending" | "published";

export interface SkillVersion {
  id: string;
  version_number: number;
  created_at: string;
  created_by_email: string | null;
  is_current: boolean;
  review_status: SkillVersionReviewStatus;
  /** The version in plugin.json, for a plugin version that has one. */
  manifest_version: string | null;
}

export interface SkillVersionPreview {
  description: string;
  instructions_markdown: string;
  files: SkillBundleFile[];
  /** The skills, integrations and plugin.json of a plugin version. */
  plugin: PluginDetail | null;
  /** The SKILL.md frontmatter YAML as stored; empty when unknown. */
  frontmatter: string;
}

export interface SkillDiffLine {
  /** "skip" stands for unchanged lines left out; `number` is the next line. */
  kind: "context" | "added" | "removed" | "skip";
  text: string;
  /** The line in the new text, or in the old text for a removed line. */
  number: number;
}

export interface SkillFileChange {
  path: string;
  status: "added" | "removed" | "modified";
  /** The newer size, or the older one for a removed file. */
  size: number;
}

/** What a version changes from the published version. */
export interface SkillVersionChanges {
  /** Null when either version has no root SKILL.md. */
  skill_md: SkillDiffLine[] | null;
  files: SkillFileChange[];
}

export interface SkillReviewRequest {
  skill_id: string;
  name: string | null;
  version_id: string;
  version_number: number;
  /** Null for a first publish. */
  published_version_number: number | null;
  author_email: string | null;
  /** When the version was saved. */
  version_created_at: string;
}

export interface SkillBundleFile {
  path: string;
  size: number;
}

export interface SkillBundleContents {
  name: string;
  description: string;
  instructions_markdown: string;
  files: SkillBundleFile[];
}

export interface GitHubImportedSkill {
  skill: CustomSkill;
}

export interface GitHubSkillNotImported {
  path: string;
  name: string;
  reason: string;
}

export interface GitHubSkillsImportResult {
  imported: GitHubImportedSkill[];
  not_imported: GitHubSkillNotImported[];
}
