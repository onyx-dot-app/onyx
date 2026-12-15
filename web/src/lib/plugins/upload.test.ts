import { BlobWriter, TextReader, ZipWriter } from "@zip.js/zip.js";
import {
  editorManifest,
  manifestField,
  pluginUploadKind,
  starterPluginFiles,
  withManifestField,
} from "@/lib/plugins/upload";

async function zip(paths: string[]): Promise<File> {
  const writer = new ZipWriter(new BlobWriter("application/zip"), {
    useWebWorkers: false,
  });
  for (const path of paths) await writer.add(path, new TextReader("{}"));
  return new File([await writer.close()], "upload.zip");
}

test.each([
  [[".claude-plugin/plugin.json", "skills/a/SKILL.md"], "plugin"],
  [["kit/.codex-plugin/plugin.json", "kit/.mcp.json"], "plugin"],
  [["kit/plugin.json"], "plugin"],
  [["SKILL.md", "notes.md"], "skill"],
  [["kit/SKILL.md"], "skill"],
  [["a/b/.claude-plugin/plugin.json"], "skill"],
])("a zip with %j is a %s upload", async (paths, kind) => {
  const file = await zip(paths);
  expect(
    await pluginUploadKind({ file, displayName: file.name, source: "zip" })
  ).toBe(kind);
});

test("a SKILL.md upload is a skill", async () => {
  const file = new File(["---"], "SKILL.md");
  expect(
    await pluginUploadKind({
      file,
      displayName: "SKILL.md",
      source: "skill-md",
    })
  ).toBe("skill");
});

describe("the plugin editor's plugin.json", () => {
  const manifest =
    '{"name": "kit", "version": "1.0.0", "author": {"name": "Ops"}}';

  test("the first manifest path that the files have as text is the plugin.json", () => {
    expect(
      editorManifest([
        { path: "plugin.json", text: "{}" },
        { path: ".claude-plugin/plugin.json", text: manifest },
      ])?.path
    ).toBe(".claude-plugin/plugin.json");
    expect(
      editorManifest([{ path: "skills/a/SKILL.md", text: "" }])
    ).toBeNull();
    expect(
      editorManifest([{ path: "plugin.json", data: new Blob(["{}"]) }])
    ).toBeNull();
  });

  test("a field reads as a string, empty when the manifest lacks it", () => {
    expect(manifestField(manifest, "name")).toBe("kit");
    expect(manifestField(manifest, "description")).toBe("");
  });

  test("a set field keeps the other fields of the manifest", () => {
    const next = withManifestField(manifest, "description", "Ops helpers.");
    expect(next && JSON.parse(next)).toEqual({
      name: "kit",
      version: "1.0.0",
      author: { name: "Ops" },
      description: "Ops helpers.",
    });
  });

  test.each(["{", "[]", '"kit"', "null"])(
    "a manifest of %s has no fields to edit",
    (text) => {
      expect(manifestField(text, "name")).toBeNull();
      expect(withManifestField(text, "name", "kit")).toBeNull();
    }
  );

  test("the starter files are a plugin.json and one skill", () => {
    const files = starterPluginFiles();
    expect(files.map((file) => file.path)).toEqual([
      ".claude-plugin/plugin.json",
      "skills/my-skill/SKILL.md",
    ]);
    expect(editorManifest(files)).not.toBeNull();
  });
});
