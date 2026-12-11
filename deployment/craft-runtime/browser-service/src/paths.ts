import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import * as NodeStream from "node:stream/promises";
import { OperationError } from "./errors.ts";

const MAX_ECHO_CHARS = 200;

export const CHAT_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

const LOOPBACK = /^(?:localhost|127\.\d+\.\d+\.\d+|\[::1\]|0\.0\.0\.0)(?:[:/?#]|$)/i;

/** Adds a scheme to bare hosts and allows only http, https and about:blank. */
export const normalizeUrl = (raw: string): string => {
  const trimmed = raw.trim();
  if (trimmed.length === 0) throw new OperationError("invalid_argument", "The URL is empty.");
  if (trimmed === "about:blank") return trimmed;
  // host:port is a bare host; any other leading "name:" is a scheme, which must be http(s).
  const hasScheme = !/^[^\s:/?#]+:\d+(?:[/?#]|$)/.test(trimmed) && /^[a-z][a-z\d+.-]*:/i.test(trimmed);
  const candidate = hasScheme ? trimmed : `${LOOPBACK.test(trimmed) ? "http" : "https"}://${trimmed}`;
  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new OperationError("invalid_argument", `Not a valid URL: ${trimmed.slice(0, MAX_ECHO_CHARS)}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:")
    throw new OperationError("invalid_argument", "Only http and https URLs can be opened.");
  return parsed.href;
};

export const chatDir = (root: string, chat: string) => NodePath.resolve(root, chat);

const outside = (relative: string) =>
  new OperationError("invalid_argument", `The path ${relative.slice(0, MAX_ECHO_CHARS)} is outside the chat session directory.`);

const isWithin = (base: string, path: string) => path === base || path.startsWith(base + NodePath.sep);

const isMissing = (error: unknown) => (error as NodeJS.ErrnoException).code === "ENOENT";

/** The real path of the nearest existing ancestor; a dangling symlink counts as outside. */
const nearestRealPath = async (path: string, relative: string): Promise<string> => {
  for (let current = path; ; current = NodePath.dirname(current)) {
    try {
      return await NodeFSP.realpath(current);
    } catch (error) {
      if (!isMissing(error) || current === NodePath.dirname(current)) throw error;
      if (await NodeFSP.lstat(current).then(() => true, () => false)) throw outside(relative);
    }
  }
};

/** Resolves a path relative to the chat session dir and rejects paths, symlinks included, that leave it. */
export const resolveInChat = async (root: string, chat: string, relative: string): Promise<string> => {
  if (relative.length === 0 || relative.includes("\0"))
    throw new OperationError("invalid_argument", "The path is empty or not valid.");
  const base = chatDir(root, chat);
  const full = NodePath.resolve(base, relative);
  if (!full.startsWith(base + NodePath.sep)) throw outside(relative);
  const realBase = await NodeFSP.realpath(base).catch((error: unknown) => {
    if (isMissing(error)) return null;
    throw error;
  });
  if (realBase !== null && !isWithin(realBase, await nearestRealPath(full, relative))) throw outside(relative);
  return full;
};

// File names are limited to 255 bytes; this leaves room for a " (n)" suffix.
const MAX_NAME_BYTES = 200;

const fitBytes = (text: string, max: number) => {
  let out = "";
  for (const char of text) {
    if (Buffer.byteLength(out + char) > max) break;
    out += char;
  }
  return out;
};

const safeFileName = (suggested: string) => {
  const name = NodePath.basename(suggested.replaceAll("\\", "/"))
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .trim();
  if (name === "" || name === "." || name === "..") return "download";
  if (Buffer.byteLength(name) <= MAX_NAME_BYTES) return name;
  const found = NodePath.extname(name);
  const ext = Buffer.byteLength(found) <= 20 ? found : "";
  return fitBytes(name.slice(0, name.length - ext.length), MAX_NAME_BYTES - Buffer.byteLength(ext)) + ext;
};

/** Where an open file really is, whatever links its path went through. */
const realPathOf = (handle: NodeFSP.FileHandle) => NodeFSP.realpath(`/proc/self/fd/${handle.fd}`);

const copyChatFilesNow = async (
  root: string,
  chat: string,
  relatives: ReadonlyArray<string>,
  dir: string,
  options: { readonly maxBytes: number; readonly signal: AbortSignal },
): Promise<Array<string>> => {
  if (relatives.length === 0) return [];
  const realBase = await NodeFSP.realpath(chatDir(root, chat));
  let used = 0;
  for (const entry of await NodeFSP.readdir(dir, { withFileTypes: true, recursive: true }))
    if (entry.isFile())
      // The rollback of another upload to this tab can delete its copies meanwhile.
      used += await NodeFSP.stat(NodePath.join(entry.parentPath, entry.name)).then(
        (stat) => stat.size,
        (error: unknown) => {
          if (isMissing(error)) return 0;
          throw error;
        },
      );
  const copies: Array<string> = [];
  try {
    for (const relative of relatives) {
      const full = await resolveInChat(root, chat, relative);
      // O_NONBLOCK: a FIFO in place of the file must not block the open.
      const source = await NodeFSP.open(full, NodeFS.constants.O_RDONLY | NodeFS.constants.O_NONBLOCK).catch(
        (error: unknown) => {
          if ((error as NodeJS.ErrnoException).code !== "EACCES") throw error;
          // The browser runs as another user than the chat's commands.
          throw new OperationError(
            "invalid_argument",
            `The browser cannot read ${relative.slice(0, MAX_ECHO_CHARS)}. Make it readable first, for example: chmod a+r ${relative.slice(0, MAX_ECHO_CHARS)}`,
          );
        },
      );
      let folder: string | null = null;
      try {
        const stat = await source.stat();
        if (!isWithin(realBase, await realPathOf(source)) || !stat.isFile()) throw outside(relative);
        if (used + stat.size > options.maxBytes)
          throw new OperationError(
            "invalid_argument",
            `The files that this tab uploads may hold ${options.maxBytes / (1 << 20)} MiB in all. Open a new tab for more.`,
          );
        folder = await NodeFSP.mkdtemp(NodePath.join(dir, "upload-"));
        const copy = NodePath.join(folder, NodePath.basename(full));
        // At most the size checked above: a file that grows meanwhile is cut, not copied on.
        if (stat.size === 0) await NodeFSP.writeFile(copy, "", { flag: "wx", mode: 0o600, signal: options.signal });
        else
          await NodeStream.pipeline(
            source.createReadStream({ autoClose: false, start: 0, end: stat.size - 1 }),
            NodeFS.createWriteStream(copy, { flags: "wx", mode: 0o600 }),
            { signal: options.signal },
          );
        used += stat.size;
        copies.push(copy);
      } catch (error) {
        if (folder !== null) await NodeFSP.rm(folder, { recursive: true, force: true }).catch(() => {});
        throw error;
      } finally {
        await source.close().catch(() => {});
      }
    }
  } catch (error) {
    await removeCopies(copies);
    throw error;
  }
  return copies;
};

// Copies into one folder run one at a time, so each counts the copies of the one before.
const folderQueues = new Map<string, Promise<unknown>>();

/**
 * Copies chat files into `dir` (private to the browser user) and returns the copies. The chat owns
 * its folder and can put a link where a checked path was, so each file is opened once, checked
 * where it really is, and read only through that handle. Chrome reads an upload later, from the copy.
 */
export const copyChatFiles = (
  root: string,
  chat: string,
  relatives: ReadonlyArray<string>,
  dir: string,
  options: { readonly maxBytes: number; readonly signal: AbortSignal },
): Promise<Array<string>> => {
  const run = (folderQueues.get(dir) ?? Promise.resolve()).then(() =>
    copyChatFilesNow(root, chat, relatives, dir, options),
  );
  const settled = run.catch(() => {});
  folderQueues.set(dir, settled);
  void settled.then(() => {
    if (folderQueues.get(dir) === settled) folderQueues.delete(dir);
  });
  return run;
};

/** Deletes upload copies that no upload uses: each sits alone in its own folder. */
export const removeCopies = (copies: ReadonlyArray<string>) =>
  Promise.all(
    copies.map((copy) => NodeFSP.rm(NodePath.dirname(copy), { recursive: true, force: true }).catch(() => {})),
  );

/**
 * Deletes the file open as `handle` from the folder that `real` names. The chat can put a link
 * where that folder was, so the name is removed through the opened folder, and only if it is still
 * this file.
 */
const removeOwnFile = async (handle: NodeFSP.FileHandle, real: string) => {
  const folder = await NodeFSP.open(NodePath.dirname(real), NodeFS.constants.O_RDONLY | NodeFS.constants.O_DIRECTORY);
  try {
    const anchored = `/proc/self/fd/${folder.fd}/${NodePath.basename(real)}`;
    const [mine, found] = await Promise.all([handle.stat(), NodeFSP.lstat(anchored)]);
    if (found.dev === mine.dev && found.ino === mine.ino) await NodeFSP.unlink(anchored);
  } finally {
    await folder.close();
  }
};

/**
 * Creates an empty file with a name not yet used in dir, opened for writing. `expectedDir` is where
 * the file must really be: a chat can put a link where `dir` was after the caller checked it.
 */
export const reserveUniqueFile = async (
  dir: string,
  suggested: string,
  expectedDir: string,
): Promise<{ name: string; handle: NodeFSP.FileHandle }> => {
  await NodeFSP.mkdir(dir, { recursive: true });
  const name = safeFileName(suggested);
  const ext = NodePath.extname(name);
  const stem = ext.length > 0 && ext.length < name.length ? name.slice(0, -ext.length) : name;
  const suffix = ext.length < name.length ? ext : "";
  for (let attempt = 0; attempt < 1000; attempt++) {
    const candidate = attempt === 0 ? name : `${stem} (${attempt})${suffix}`;
    const handle = await NodeFSP.open(NodePath.join(dir, candidate), "wx", 0o644).catch((error: unknown) => {
      if ((error as NodeJS.ErrnoException).code === "EEXIST") return null;
      throw error;
    });
    if (handle === null) continue;
    // The chat can remove the file before this check.
    const real = await realPathOf(handle).catch(async (error: unknown) => {
      await handle.close().catch(() => {});
      throw error;
    });
    if (NodePath.dirname(real) !== expectedDir) {
      await removeOwnFile(handle, real).catch(() => {});
      await handle.close().catch(() => {});
      throw new Error("The downloads folder moved while the file was saved.");
    }
    return { name: candidate, handle };
  }
  throw new Error("Could not find a free download file name.");
};
