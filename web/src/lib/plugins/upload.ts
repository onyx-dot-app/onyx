import type {
  BundleEditorFile,
  PreparedSkillBundle,
} from "@/lib/skills/bundleUpload";

export const PLUGIN_MANIFEST_PATHS: readonly string[] = [
  ".claude-plugin/plugin.json",
  ".codex-plugin/plugin.json",
  "plugin.json",
];

/** The bundle folder that Onyx writes a plugin's command skills into on
 * each read (`COMMAND_SKILLS_DIR` in backend/onyx/skills/plugin_commands.py).
 * A file that an upload puts there is replaced. */
export const COMMAND_SKILLS_DIR = "onyx-commands";

/** The files that the plugin editor starts a plugin with. */
export function starterPluginFiles(): BundleEditorFile[] {
  return [
    {
      path: ".claude-plugin/plugin.json",
      text: `${JSON.stringify(
        { name: "my-plugin", description: "", version: "1.0.0" },
        null,
        2
      )}\n`,
    },
    {
      path: "skills/my-skill/SKILL.md",
      text: "---\nname: my-skill\ndescription: What the skill does, and when to use it.\n---\n\nWrite the instructions of the skill here.\n",
    },
  ];
}

/** The plugin.json of an editor's files: the first manifest path that the
 * files have as text. */
export function editorManifest(
  files: readonly BundleEditorFile[]
): { path: string; text: string } | null {
  for (const path of PLUGIN_MANIFEST_PATHS) {
    const file = files.find((item) => item.path === path);
    if (file && "text" in file) return file;
  }
  return null;
}

/** The value of a string field of a plugin.json text, empty when the field
 * is missing or not a string. Null when the text is not a JSON object. */
export function manifestField(text: string, field: string): string | null {
  const parsed = parseManifest(text);
  if (parsed === null) return null;
  const value = parsed[field];
  return typeof value === "string" ? value : "";
}

/** A plugin.json text with one string field set, its other fields kept.
 * Null when the text is not a JSON object. */
export function withManifestField(
  text: string,
  field: string,
  value: string
): string | null {
  const parsed = parseManifest(text);
  if (parsed === null) return null;
  return `${JSON.stringify({ ...parsed, [field]: value }, null, 2)}\n`;
}

function parseManifest(text: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(text);
    return typeof parsed === "object" &&
      parsed !== null &&
      !Array.isArray(parsed)
      ? { ...parsed }
      : null;
  } catch {
    return null;
  }
}

export async function zipHasPluginManifest(file: File): Promise<boolean> {
  const { BlobReader, ZipReader } = await import("@zip.js/zip.js");
  const reader = new ZipReader(new BlobReader(file));
  try {
    const entries = await reader.getEntries();
    return entries.some((entry) => {
      const path = entry.filename.replace(/^\.?\//, "");
      if (PLUGIN_MANIFEST_PATHS.includes(path)) return true;
      const slash = path.indexOf("/");
      return slash > 0 && PLUGIN_MANIFEST_PATHS.includes(path.slice(slash + 1));
    });
  } finally {
    await reader.close();
  }
}

export type PluginUploadKind = "plugin" | "skill";

export async function pluginUploadKind(
  bundle: PreparedSkillBundle
): Promise<PluginUploadKind> {
  if (bundle.source === "skill-md") return "skill";
  return (await zipHasPluginManifest(bundle.file)) ? "plugin" : "skill";
}
