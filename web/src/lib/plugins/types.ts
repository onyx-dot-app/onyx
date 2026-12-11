import type {
  IntegrationStateReason,
  MemberIntegrationState,
} from "@/lib/integrations/types";

export type PluginUnusedPart =
  | "commands"
  | "agents"
  | "hooks"
  | "lsp_servers"
  | "output_styles"
  | "bin"
  | "themes"
  | "monitors";

export interface PluginAuthor {
  name: string | null;
  email: string | null;
  url: string | null;
}

export interface PluginManifest {
  name: string;
  version: string | null;
  description: string | null;
  author: PluginAuthor | null;
  homepage: string | null;
  repository: string | null;
  license: string | null;
  keywords: string[];
  unused_parts: PluginUnusedPart[];
}

export type PluginNeedUrlProblem = "variable" | "credential" | "invalid";

export interface PluginNeed {
  kind: "mcp";
  name: string;
  url: string | null;
  transport: string | null;
  url_problem: PluginNeedUrlProblem | null;
  supported: boolean;
  /** The user's member state of the integration that serves the need. */
  state: MemberIntegrationState;
  reason: IntegrationStateReason | null;
  integration_id: number | null;
  /** The catalog entry that serves the need, when no integration does. */
  catalog_key: string | null;
  /** The user can set the need up: the catalog entry, the integration or
   * the server. */
  can_set_up: boolean;
}

export interface PluginSkillSummary {
  path: string;
  name: string;
  description: string;
}

/** One entry of a plugin's hook config (Claude Code hook spec). */
export interface PluginHook {
  event: string;
  /** Null matches every tool. */
  matcher: string | null;
  type: string;
  command: string | null;
  /** A preset hook's argument templates, by argument name. */
  arguments: Record<string, string> | null;
  timeout_seconds: number | null;
  block_on_failure: boolean;
  /** Why Onyx does not run the entry; null when it does. */
  unsupported_reason: string | null;
  supported: boolean;
}

export interface PluginDetail {
  manifest: PluginManifest | null;
  skills: PluginSkillSummary[];
  needs: PluginNeed[];
  hooks: PluginHook[];
}

export interface PluginUploadSkill extends PluginSkillSummary {
  warnings: string[];
}

interface PluginUploadTargetBase {
  plugin_name: string;
  version_number: number;
  /** A new plugin whose name the user's "My uploads" already holds. */
  name_taken: boolean;
}

export type PluginUploadTarget =
  | (PluginUploadTargetBase & { kind: "new_version"; plugin_id: string })
  | (PluginUploadTargetBase & { kind: "new_plugin"; plugin_id: null });

export interface PluginUploadPreview {
  manifest: PluginManifest;
  skills: PluginUploadSkill[];
  needs: PluginNeed[];
  hooks: PluginHook[];
  warnings: string[];
  target: PluginUploadTarget;
  will_enable: boolean;
  /** The files equal the current version's files, so a save adds no version. */
  unchanged: boolean;
}
