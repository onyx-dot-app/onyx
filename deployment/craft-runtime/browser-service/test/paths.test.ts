import * as assert from "node:assert/strict";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { after, before, describe, test } from "node:test";
import { readStagedFiles, saveDownloadFile, UPLOAD_MAX_FILES } from "../src/paths.ts";

describe("saveDownloadFile", () => {
  let chat = "";
  let dir = "";
  before(async () => {
    chat = await NodeFSP.realpath(await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-paths-")));
    dir = NodePath.join(chat, "downloads");
  });
  after(async () => {
    await NodeFSP.rm(chat, { recursive: true, force: true });
  });

  test("returns the name that finds the written file", async () => {
    await NodeFSP.mkdir(dir, { recursive: true });
    const name = await saveDownloadFile(dir, dir, "report.txt", () => "content");
    assert.equal(name, "report.txt");
    assert.equal(await NodeFSP.readFile(NodePath.join(dir, name), "utf8"), "content");
  });

  // The chat moves the folder after the check and puts another in its place with a file of the
  // same name. The save must fail, so no viewer hears of a name that finds the other file.
  test("fails when the folder moved while the bytes were written", async () => {
    await NodeFSP.rm(dir, { recursive: true, force: true });
    await NodeFSP.mkdir(dir);
    async function* swapThenWrite() {
      await NodeFSP.rename(dir, NodePath.join(chat, "moved"));
      await NodeFSP.mkdir(dir);
      await NodeFSP.writeFile(NodePath.join(dir, "data.txt"), "other");
      yield Buffer.from("downloaded");
    }
    await assert.rejects(saveDownloadFile(dir, dir, "data.txt", swapThenWrite), /moved/);
    assert.equal(await NodeFSP.readFile(NodePath.join(dir, "data.txt"), "utf8"), "other");
    assert.equal(await NodeFSP.readFile(NodePath.join(chat, "moved", "data.txt"), "utf8"), "");
  });

  test("a failed save frees its name", async () => {
    await NodeFSP.rm(dir, { recursive: true, force: true });
    await NodeFSP.mkdir(dir);
    async function* fail(): AsyncGenerator<Buffer> {
      yield Buffer.from("part");
      throw new Error("the source failed");
    }
    await assert.rejects(saveDownloadFile(dir, dir, "report.txt", fail), /source failed/);
    assert.deepEqual(await NodeFSP.readdir(dir), []);
    assert.equal(await saveDownloadFile(dir, dir, "report.txt", () => "content"), "report.txt");
  });

  // An open stream keeps its file, also after the file is deleted.
  test("opens the source only for a reserved name, and always closes it", async () => {
    await NodeFSP.rm(dir, { recursive: true, force: true });
    await NodeFSP.mkdir(dir);
    const source = NodePath.join(chat, "source.bin");
    await NodeFSP.writeFile(source, "bytes");
    for (let n = 0; n < 1000; n++) await NodeFSP.writeFile(NodePath.join(dir, n === 0 ? "a.bin" : `a (${n}).bin`), "");
    const opened: Array<NodeFS.ReadStream> = [];
    const open = () => {
      const stream = NodeFS.createReadStream(source);
      opened.push(stream);
      return stream;
    };
    await assert.rejects(saveDownloadFile(dir, dir, "a.bin", open), /free download file name/);
    assert.equal(opened.length, 0);

    await NodeFSP.rm(dir, { recursive: true, force: true });
    await NodeFSP.mkdir(dir);
    assert.equal(await saveDownloadFile(dir, dir, "a.bin", open), "a.bin");
    assert.equal(opened.length, 1);
    assert.equal(opened[0]?.destroyed, true);
    assert.equal(await NodeFSP.readFile(NodePath.join(dir, "a.bin"), "utf8"), "bytes");
  });
});

describe("readStagedFiles", () => {
  // A page can check File.type, so audio, video and documents must not go as octet-stream.
  test("gives each staged file the type of its extension", async () => {
    const root = await NodeFSP.realpath(await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-stage-")));
    try {
      const expected: Record<string, string> = {
        "clip.webm": "video/webm",
        "voice.wav": "audio/wav",
        "song.OGG": "audio/ogg",
        "memo.m4a": "audio/mp4",
        "movie.mov": "video/quicktime",
        "photo.heic": "image/heic",
        "slides.ppt": "application/vnd.ms-powerpoint",
        "report.pdf": "application/pdf",
        "data.unknownext": "application/octet-stream",
      };
      const paths = Object.keys(expected).map((name, n) => NodePath.join(root, "chat", "s1", String(n), name));
      for (const path of paths) {
        await NodeFSP.mkdir(NodePath.dirname(path), { recursive: true });
        await NodeFSP.writeFile(path, "x");
      }
      const { files } = await readStagedFiles(root, "chat", paths);
      assert.deepEqual(Object.fromEntries(files.map((file) => [file.name, file.mimeType])), expected);
    } finally {
      await NodeFSP.rm(root, { recursive: true, force: true });
    }
  });

  test("refuses more files than the daemon stages for one upload", async () => {
    const root = await NodeFSP.realpath(await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-stage-")));
    try {
      const path = NodePath.join(root, "chat", "s1", "0", "a.txt");
      await NodeFSP.mkdir(NodePath.dirname(path), { recursive: true });
      await NodeFSP.writeFile(path, "x");
      await assert.rejects(readStagedFiles(root, "chat", Array(UPLOAD_MAX_FILES + 1).fill(path)), /at most 20 files/);
      const { files } = await readStagedFiles(root, "chat", Array(UPLOAD_MAX_FILES).fill(path));
      assert.equal(files.length, UPLOAD_MAX_FILES);
    } finally {
      await NodeFSP.rm(root, { recursive: true, force: true });
    }
  });

  // The daemon removes an old stage at any time. An answer opens all its files first, so a removal
  // during its reads takes no file from it.
  test("reads every file of an answer when its stage goes during the reads", async () => {
    const root = await NodeFSP.realpath(await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-stage-")));
    try {
      const stage = NodePath.join(root, "chat", "s1");
      const paths = [NodePath.join(stage, "0", "a.txt"), NodePath.join(stage, "1", "b.txt")];
      for (const [n, path] of paths.entries()) {
        await NodeFSP.mkdir(NodePath.dirname(path), { recursive: true });
        await NodeFSP.writeFile(path, `file ${n}`);
      }
      const probe = await NodeFSP.open(paths[0]!, "r");
      const proto = Object.getPrototypeOf(probe) as { read: (...args: Array<unknown>) => Promise<unknown> };
      await probe.close();
      const read = proto.read;
      proto.read = async function (this: unknown, ...args: Array<unknown>) {
        const result = await read.apply(this, args);
        await NodeFSP.rm(stage, { recursive: true, force: true });
        return result;
      };
      try {
        const { files } = await readStagedFiles(root, "chat", paths);
        assert.deepEqual(
          files.map((file) => file.buffer.toString()),
          ["file 0", "file 1"],
        );
      } finally {
        proto.read = read;
      }
    } finally {
      await NodeFSP.rm(root, { recursive: true, force: true });
    }
  });
});
