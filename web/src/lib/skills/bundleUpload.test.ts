import {
  BlobReader,
  BlobWriter,
  TextReader,
  TextWriter,
  ZipReader,
  ZipWriter,
  type FileEntry,
} from "@zip.js/zip.js";
import type { FileWithPath } from "react-dropzone";
import {
  mergeSkillFilesUploads,
  prepareSkillBundleUpload,
  prepareSkillFilesUpload,
  readUploadedFileText,
  SkillUnsupportedFileError,
  packageBundleFiles,
  readBundleFiles,
} from "./bundleUpload";

function fileAt(path: string, content: string): FileWithPath {
  const file = new File([content], path.split("/").at(-1)!, {
    type: "text/plain",
    lastModified: 1_700_000_000_000,
  }) as FileWithPath;
  Object.defineProperty(file, "path", { value: path });
  return file;
}

async function zipFile(entries: Record<string, string>): Promise<FileWithPath> {
  const writer = new ZipWriter(new BlobWriter("application/zip"));
  for (const [path, content] of Object.entries(entries)) {
    await writer.add(path, new TextReader(content));
  }
  const blob = await writer.close();
  return new File([blob], "files.zip", {
    type: "application/zip",
  }) as FileWithPath;
}

/** A stored ZIP of empty files, written directly: building thousands of
 * entries through ZipWriter one at a time takes seconds. */
function emptyFilesZip(names: readonly string[]): FileWithPath {
  const encoded = names.map((name) => new TextEncoder().encode(name));
  const nameBytes = encoded.reduce((sum, name) => sum + name.length, 0);
  const centralSize = 46 * names.length + nameBytes;
  const centralOffset = 30 * names.length + nameBytes;
  const bytes = new Uint8Array(centralOffset + centralSize + 22);
  const view = new DataView(bytes.buffer);
  const dosDate = (1 << 5) | 1;
  let local = 0;
  let central = centralOffset;
  for (const name of encoded) {
    view.setUint32(local, 0x04034b50, true);
    view.setUint16(local + 4, 20, true);
    view.setUint16(local + 12, dosDate, true);
    view.setUint16(local + 26, name.length, true);
    bytes.set(name, local + 30);
    view.setUint32(central, 0x02014b50, true);
    view.setUint16(central + 4, 20, true);
    view.setUint16(central + 6, 20, true);
    view.setUint16(central + 14, dosDate, true);
    view.setUint16(central + 28, name.length, true);
    view.setUint32(central + 42, local, true);
    bytes.set(name, central + 46);
    local += 30 + name.length;
    central += 46 + name.length;
  }
  view.setUint32(central, 0x06054b50, true);
  view.setUint16(central + 8, names.length, true);
  view.setUint16(central + 10, names.length, true);
  view.setUint32(central + 12, centralSize, true);
  view.setUint32(central + 16, centralOffset, true);
  return new File([bytes], "files.zip", {
    type: "application/zip",
  }) as FileWithPath;
}

describe("skill bundle upload preparation", () => {
  it("passes through one ZIP file", async () => {
    const zip = fileAt("./example.zip", "zip bytes");

    const prepared = await prepareSkillBundleUpload([zip]);

    expect(prepared).toEqual({
      file: zip,
      displayName: "example.zip",
      source: "zip",
    });
  });

  it("passes through a standalone SKILL.md", async () => {
    const skillMd = fileAt("./SKILL.md", "instructions");

    const prepared = await prepareSkillBundleUpload([skillMd]);

    expect(prepared).toEqual({
      file: skillMd,
      displayName: "SKILL.md",
      source: "skill-md",
    });
  });

  it("packages a dropped folder as a canonical ZIP", async () => {
    const prepared = await prepareSkillBundleUpload([
      fileAt("/example/SKILL.md", "instructions"),
      fileAt("/example/scripts/helper.py", "print('hello')"),
    ]);

    expect(prepared.source).toBe("folder");
    expect(prepared.file.name).toBe("example.zip");

    const reader = new ZipReader(new BlobReader(prepared.file));
    const entries = await reader.getEntries();
    expect(entries.map((entry) => entry.filename)).toEqual([
      "scripts/helper.py",
      "SKILL.md",
    ]);
    const skillMd = entries.find(
      (entry): entry is FileEntry =>
        entry.filename === "SKILL.md" && !entry.directory
    );
    expect(await skillMd!.getData(new TextWriter())).toBe("instructions");
    await reader.close();
  });

  it("rejects a folder without top-level SKILL.md", async () => {
    await expect(
      prepareSkillBundleUpload([
        fileAt("/example/nested/SKILL.md", "instructions"),
      ])
    ).rejects.toThrow("must contain SKILL.md at its top level");
  });

  it("packages a plugin folder only when plugins are allowed", async () => {
    const files = [
      fileAt("/kit/.claude-plugin/plugin.json", "{}"),
      fileAt("/kit/skills/review/SKILL.md", "instructions"),
    ];
    await expect(prepareSkillBundleUpload(files)).rejects.toThrow(
      "must contain SKILL.md at its top level"
    );

    const prepared = await prepareSkillBundleUpload(files, {
      allowPlugin: true,
    });
    expect(prepared.source).toBe("folder");
    const reader = new ZipReader(new BlobReader(prepared.file));
    expect((await reader.getEntries()).map((entry) => entry.filename)).toEqual([
      ".claude-plugin/plugin.json",
      "skills/review/SKILL.md",
    ]);
    await reader.close();
  });

  it("rejects a folder with neither SKILL.md nor a plugin manifest", async () => {
    await expect(
      prepareSkillBundleUpload([fileAt("/kit/skills/review/SKILL.md", "x")], {
        allowPlugin: true,
      })
    ).rejects.toThrow("SKILL.md or a plugin.json manifest");
  });

  it("names a single file that is not a ZIP or SKILL.md", async () => {
    await expect(
      prepareSkillBundleUpload([fileAt("./helper.py", "print(1)")])
    ).rejects.toThrow(new SkillUnsupportedFileError("helper.py"));
  });

  it("rejects files from multiple roots", async () => {
    await expect(
      prepareSkillBundleUpload([
        fileAt("/example/SKILL.md", "instructions"),
        fileAt("/other/helper.py", "print('hello')"),
      ])
    ).rejects.toThrow("one ZIP, SKILL.md, or skill folder at a time");
  });

  it("ignores operating system metadata", async () => {
    const prepared = await prepareSkillBundleUpload([
      fileAt("/example/SKILL.md", "instructions"),
      fileAt("/example/.DS_Store", "metadata"),
      fileAt("/__MACOSX/example/._SKILL.md", "resource fork"),
    ]);

    const reader = new ZipReader(new BlobReader(prepared.file));
    const entries = await reader.getEntries();
    expect(entries.map((entry) => entry.filename)).toEqual(["SKILL.md"]);
    await reader.close();
  });
});

describe("skill file upload preparation", () => {
  it("passes through a single file", async () => {
    const file = fileAt("./notes.md", "notes");

    await expect(prepareSkillFilesUpload([file])).resolves.toEqual({
      file,
      displayName: "notes.md",
      entries: [{ path: "notes.md", size: 5 }],
      containsSkillMd: false,
    });
  });

  it("detects SKILL.md inside a ZIP before upload", async () => {
    const file = await zipFile({
      "bundle/SKILL.md": "instructions",
      "bundle/reference.md": "reference",
    });

    const prepared = await prepareSkillFilesUpload([file]);

    expect(prepared).toMatchObject({
      file,
      displayName: "files.zip",
      entries: null,
      containsSkillMd: true,
    });
  });

  it("lists the files of a ZIP of supporting files by their paths", async () => {
    const file = await zipFile({
      "references/guide.md": "guide",
      "notes.md": "notes",
      "__MACOSX/._notes.md": "metadata",
      "references/._guide.md": "metadata",
    });

    const prepared = await prepareSkillFilesUpload([file]);

    expect(prepared).toEqual({
      file,
      displayName: "files.zip",
      entries: [
        { path: "references/guide.md", size: 5 },
        { path: "notes.md", size: 5 },
      ],
      containsSkillMd: false,
    });
  });

  it("preserves a dropped folder in the generated ZIP", async () => {
    const prepared = await prepareSkillFilesUpload([
      fileAt("/scripts/run.py", "print('hello')"),
      fileAt("/scripts/lib/util.py", "pass"),
    ]);

    const reader = new ZipReader(new BlobReader(prepared.file));
    const entries = await reader.getEntries();
    expect(entries.map((entry) => entry.filename)).toEqual([
      "scripts/run.py",
      "scripts/lib/util.py",
    ]);
    expect(prepared.containsSkillMd).toBe(false);
    await reader.close();
  });

  it("rejects a ZIP mixed with other selected files", async () => {
    await expect(
      prepareSkillFilesUpload([
        fileAt("./files.zip", "zip"),
        fileAt("./notes.md", "notes"),
      ])
    ).rejects.toThrow("Upload ZIP files separately");
  });
});

describe("merging skill file uploads", () => {
  async function contents(
    file: File | undefined
  ): Promise<Record<string, string>> {
    if (!file) return {};
    const reader = new ZipReader(new BlobReader(file));
    const out: Record<string, string> = {};
    for (const entry of await reader.getEntries()) {
      if (entry.directory) continue;
      out[entry.filename] = await (entry as FileEntry).getData(
        new TextWriter()
      );
    }
    await reader.close();
    return out;
  }

  it("joins files, ZIPs and a bundle, with the bundle's SKILL.md at the root", async () => {
    const bundle = await zipFile({
      "my-skill/SKILL.md": "---\nname: my-skill\n---",
      "my-skill/references/guide.md": "guide",
      "my-skill/template.md": "old template",
    });
    const merged = await mergeSkillFilesUploads(
      [
        {
          file: bundle,
          displayName: "my-skill.zip",
          entries: [
            { path: "references/guide.md", size: 5 },
            { path: "template.md", size: 12 },
          ],
          containsSkillMd: true,
        },
        await prepareSkillFilesUpload([fileAt("template.md", "new template")]),
        await prepareSkillFilesUpload([
          await zipFile({ "scripts/run.sh": "run", "notes.md": "notes" }),
        ]),
      ],
      new Set(["notes.md"])
    );

    expect(await contents(merged)).toEqual({
      "SKILL.md": "---\nname: my-skill\n---",
      "references/guide.md": "guide",
      "scripts/run.sh": "run",
      "template.md": "new template",
    });
  });

  it("stops before unpacking a ZIP past the server's file limit", async () => {
    const names = Array.from({ length: 5_001 }, (_, index) => `f${index}.md`);
    const upload = await prepareSkillFilesUpload([emptyFilesZip(names)]);
    await expect(
      mergeSkillFilesUploads([upload], new Set())
    ).rejects.toMatchObject({ limit: "files", max: 5_000 });
  });

  it("gives no upload when every file was removed", async () => {
    const upload = await prepareSkillFilesUpload([fileAt("a.md", "a")]);
    expect(await mergeSkillFilesUploads([upload], new Set(["a.md"]))).toBe(
      undefined
    );
  });
});

describe("reading the text of an added skill file", () => {
  it("reads a single file at its own path only", async () => {
    const upload = await prepareSkillFilesUpload([
      fileAt("notes.md", "# Notes"),
    ]);
    expect(await readUploadedFileText(upload, "notes.md")).toBe("# Notes");
    expect(await readUploadedFileText(upload, "other.md")).toBeNull();
  });

  it("reads a file from a folder upload by its path", async () => {
    const upload = await prepareSkillFilesUpload([
      fileAt("references/guide.md", "guide"),
      fileAt("references/style.md", "style"),
    ]);
    expect(await readUploadedFileText(upload, "references/style.md")).toBe(
      "style"
    );
  });

  it("reads a file from a ZIP of supporting files by its path", async () => {
    const upload = await prepareSkillFilesUpload([
      await zipFile({ "references/guide.md": "guide", "notes.md": "notes" }),
    ]);
    expect(await readUploadedFileText(upload, "references/guide.md")).toBe(
      "guide"
    );
  });

  it("reads a bundle's file by its path beside SKILL.md", async () => {
    const upload = {
      file: await zipFile({
        "my-skill/SKILL.md": "---\nname: my-skill\n---",
        "my-skill/references/guide.md": "guide",
      }),
      displayName: "my-skill.zip",
      entries: [{ path: "references/guide.md", size: 5 }],
      containsSkillMd: true,
    };
    expect(await readUploadedFileText(upload, "references/guide.md")).toBe(
      "guide"
    );
  });

  it("gives no text for a binary or a large file", async () => {
    const binary = await prepareSkillFilesUpload([
      fileAt("image.png", "PNG\u0000data"),
    ]);
    const large = await prepareSkillFilesUpload([
      fileAt("big.txt", "a".repeat(1024 * 1024 + 1)),
    ]);
    expect(await readUploadedFileText(binary, "image.png")).toBeNull();
    expect(await readUploadedFileText(large, "big.txt")).toBeNull();
  });
});

describe("the file editor's bundle", () => {
  it("writes a text file that the editor did not change with its saved bytes", async () => {
    // A byte order mark and CRLF line ends do not survive as text.
    const bytes = new Uint8Array([0xef, 0xbb, 0xbf, 0x61, 0x0d, 0x0a, 0x62]);
    const first = await packageBundleFiles("kit.zip", [
      { path: "notes.md", data: new Blob([bytes]) },
    ]);
    const [read] = await readBundleFiles(first.file, () => false);
    expect(read).toMatchObject({ path: "notes.md", text: "a\r\nb" });

    const again = await packageBundleFiles("kit.zip", read ? [read] : []);
    const reader = new ZipReader(new BlobReader(again.file));
    const [entry] = await reader.getEntries();
    expect(entry && !entry.directory && entry.uncompressedSize).toBe(7);
    await reader.close();
  });

  it("packs the files into a ZIP that reads back the same, without skipped paths", async () => {
    const binary = new Blob([new Uint8Array([0, 1, 2, 0])]);
    const packed = await packageBundleFiles("kit.zip", [
      { path: "skills/a/SKILL.md", text: "---\nname: a\n---\n" },
      { path: ".claude-plugin/plugin.json", text: '{"name": "kit"}' },
      { path: "assets/logo.bin", data: binary },
      { path: "onyx-commands/command-x/SKILL.md", text: "generated" },
    ]);
    expect(packed).toMatchObject({ displayName: "kit.zip", source: "zip" });

    const files = await readBundleFiles(packed.file, (path) =>
      path.startsWith("onyx-commands/")
    );

    expect(files.map((file) => file.path)).toEqual([
      ".claude-plugin/plugin.json",
      "assets/logo.bin",
      "skills/a/SKILL.md",
    ]);
    expect(files[0]).toMatchObject({
      path: ".claude-plugin/plugin.json",
      text: '{"name": "kit"}',
    });
    // A file that is not text keeps its bytes for the next save.
    const logo = files[1];
    expect(logo && "data" in logo && logo.data.size).toBe(4);
  });
});
