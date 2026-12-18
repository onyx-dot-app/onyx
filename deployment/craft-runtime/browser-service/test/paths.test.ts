import * as assert from "node:assert/strict";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { after, before, describe, test } from "node:test";
import { saveDownloadFile } from "../src/paths.ts";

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
