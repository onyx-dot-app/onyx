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

export type PluginNeedState =
  | "on"
  | "turn_on"
  | "sign_in"
  | "no_access"
  | "turned_off"
  | "not_added"
  | "not_supported";

export type PluginNeedUrlProblem = "variable" | "credential" | "invalid";

export interface PluginNeed {
  kind: "mcp";
  name: string;
  url: string | null;
  transport: string | null;
  url_problem: PluginNeedUrlProblem | null;
  supported: boolean;
  state: PluginNeedState;
  integration_id: number | null;
}

export interface PluginSkillSummary {
  path: string;
  name: string;
  description: string;
}

export interface PluginDetail {
  manifest: PluginManifest | null;
  skills: PluginSkillSummary[];
  needs: PluginNeed[];
  /** The pre-tool hooks of the version, each with its script. */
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

/** A pre-tool hook of a plugin that Onyx runs, without its script text. */
export interface PluginHookSummary {
  /** As the plugin wrote it: mcp__<server>__<tool>. */
  matcher: string;
  /** The plugin's MCP server that the matcher names. */
  need_name: string;
  tool_name: string;
  script_path: string;
  sets_arguments: string[];
  reads_headers: string[];
}

/** A pre-tool hook of a plugin with the text of its script. */
export interface PluginHook extends PluginHookSummary {
  script: string;
}

export type PluginHookChangeKind =
  | "added"
  | "changed"
  | "unchanged"
  | "removed";

export interface ScriptDiffLine {
  kind: "context" | "added" | "removed";
  content: string;
}

/** What a plugin version changes in one hook of the published version. */
export interface PluginHookChange {
  kind: PluginHookChangeKind;
  /** The hook of the reviewed version; the published hook when removed. */
  hook: PluginHook;
  /** The published hook, when changed. */
  previous: PluginHook | null;
  /** The URL of the MCP server that the hook names. The hook runs on the
   * integrations that reach it. */
  server_url: string | null;
  /** The published URL, when the server URL of a changed hook changed. */
  previous_server_url: string | null;
  /** Every line of the script, from the published one to the reviewed one. */
  script_diff: ScriptDiffLine[];
}

export interface PluginUploadPreview {
  manifest: PluginManifest;
  skills: PluginUploadSkill[];
  needs: PluginNeed[];
  /** The hooks that Onyx runs. `warnings` holds each skipped hook. */
  hooks: PluginHookSummary[];
  warnings: string[];
  target: PluginUploadTarget;
  will_enable: boolean;
  /** The files equal the current version's files, so a save adds no version. */
  unchanged: boolean;
}
