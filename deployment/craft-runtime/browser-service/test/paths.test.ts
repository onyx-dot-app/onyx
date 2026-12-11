import * as assert from "node:assert/strict";
import * as NodeChild from "node:child_process";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { test } from "node:test";
import { copyChatFiles, reserveUniqueFile } from "../src/paths.ts";
import { afterNextCall } from "./helpers.ts";

const CHAT = "5f0e3c1a-8b2d-4e6f-9a1b-2c3d4e5f6a7b";

const options = { maxBytes: 1 << 20, signal: AbortSignal.timeout(30_000) };

const tempDir = () => NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-paths-"));

test("a download is not written where a link put the folder after the check", async () => {
  const root = await tempDir();
  const downloads = NodePath.join(root, CHAT, "downloads");
  const elsewhere = NodePath.join(root, "profile");
  await NodeFSP.mkdir(downloads, { recursive: true });
  await NodeFSP.mkdir(elsewhere);
  const link = NodePath.join(root, CHAT, "swapped");
  await NodeFSP.symlink(elsewhere, link);

  await assert.rejects(reserveUniqueFile(link, "Cookies", await NodeFSP.realpath(downloads)), /moved/);
  assert.deepEqual(await NodeFSP.readdir(elsewhere), []);

  // After the file is resolved, the chat swaps its folder for a link to the profile.
  await NodeFSP.writeFile(NodePath.join(elsewhere, "Cookies"), "secret");
  const decoy = NodePath.join(root, CHAT, "decoy");
  await NodeFSP.mkdir(decoy);
  const expected = await NodeFSP.realpath(downloads);
  afterNextCall("realpath", async () => {
    await NodeFSP.rename(decoy, `${decoy}-moved`);
    await NodeFSP.symlink(elsewhere, decoy);
  });
  await assert.rejects(reserveUniqueFile(decoy, "Cookies", expected), /moved/);
  assert.equal(await NodeFSP.readFile(NodePath.join(elsewhere, "Cookies"), "utf8"), "secret");

  const reserved = await reserveUniqueFile(downloads, "report.txt", await NodeFSP.realpath(downloads));
  await reserved.handle.close();
  assert.equal(reserved.name, "report.txt");
});

test("uploads are private copies, an empty batch or file reads nothing, and a FIFO or a link out of the chat is refused", async () => {
  const root = await tempDir();
  const chat = NodePath.join(root, CHAT);
  const copies = await tempDir();
  await NodeFSP.mkdir(chat);
  await NodeFSP.writeFile(NodePath.join(chat, "notes.txt"), "hello");
  await NodeFSP.writeFile(NodePath.join(root, "secret"), "secret");
  await NodeFSP.symlink(NodePath.join(root, "secret"), NodePath.join(chat, "link.txt"));
  NodeChild.execFileSync("mkfifo", [NodePath.join(chat, "pipe")]);

  const [copy] = await copyChatFiles(root, CHAT, ["notes.txt"], copies, options);
  assert.ok(copy?.startsWith(copies + NodePath.sep));
  assert.equal(NodePath.basename(copy ?? ""), "notes.txt");
  assert.equal(await NodeFSP.readFile(copy ?? "", "utf8"), "hello");
  for (const path of ["link.txt", "pipe"])
    await assert.rejects(copyChatFiles(root, CHAT, [path], copies, options), /outside the chat/, path);

  // A cancelled picker sends no files, also for a chat that has no folder yet.
  assert.deepEqual(await copyChatFiles(root, "0f0e3c1a-8b2d-4e6f-9a1b-2c3d4e5f6a7b", [], copies, options), []);

  // An empty file that grows after the size check gives an empty copy.
  await NodeFSP.writeFile(NodePath.join(chat, "empty.txt"), "");
  afterNextCall("mkdtemp", () => NodeFSP.appendFile(NodePath.join(chat, "empty.txt"), "grown"));
  const [empty] = await copyChatFiles(root, CHAT, ["empty.txt"], copies, options);
  assert.equal(await NodeFSP.readFile(empty ?? "", "utf8"), "");
});

test("a batch with a file that fails leaves no copies", async () => {
  const root = await tempDir();
  const chat = NodePath.join(root, CHAT);
  const copies = await tempDir();
  await NodeFSP.mkdir(chat);
  await NodeFSP.writeFile(NodePath.join(chat, "notes.bin"), "x");
  await assert.rejects(copyChatFiles(root, CHAT, ["notes.bin", "missing.txt"], copies, options));
  assert.deepEqual(await NodeFSP.readdir(copies), []);

  await NodeFSP.writeFile(NodePath.join(chat, "empty.txt"), "");
  const late = { ...options, signal: AbortSignal.abort() };
  await assert.rejects(copyChatFiles(root, CHAT, ["empty.txt"], copies, late), { name: "AbortError" });
  assert.deepEqual(await NodeFSP.readdir(copies), []);
});

test("copies that run at the same time share the tab's budget, and a refused copy leaves nothing", async () => {
  const root = await tempDir();
  const chat = NodePath.join(root, CHAT);
  const copies = await tempDir();
  await NodeFSP.mkdir(chat);
  await NodeFSP.writeFile(NodePath.join(chat, "a.bin"), Buffer.alloc(600));
  await NodeFSP.writeFile(NodePath.join(chat, "b.bin"), Buffer.alloc(600));
  const budget = { maxBytes: 1000, signal: AbortSignal.timeout(30_000) };
  const results = await Promise.allSettled([
    copyChatFiles(root, CHAT, ["a.bin"], copies, budget),
    copyChatFiles(root, CHAT, ["b.bin"], copies, budget),
  ]);
  assert.deepEqual(results.map((r) => r.status).sort(), ["fulfilled", "rejected"]);
  assert.equal((await NodeFSP.readdir(copies)).length, 1);

  // Another upload's rollback deletes its copy while this copy counts the folder.
  const [doomed] = await NodeFSP.readdir(copies);
  afterNextCall("readdir", () => NodeFSP.rm(NodePath.join(copies, doomed ?? ""), { recursive: true }));
  assert.equal((await copyChatFiles(root, CHAT, ["b.bin"], copies, budget)).length, 1);
});

test("a file that the browser cannot read gets a way to fix it", { skip: process.getuid?.() === 0 }, async () => {
  const root = await tempDir();
  const chat = NodePath.join(root, CHAT);
  const copies = await tempDir();
  await NodeFSP.mkdir(chat);
  await NodeFSP.writeFile(NodePath.join(chat, "private.txt"), "x", { mode: 0o000 });
  await assert.rejects(copyChatFiles(root, CHAT, ["private.txt"], copies, options), /chmod a\+r private\.txt/);
});
