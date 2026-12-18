import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import * as NodeStream from "node:stream";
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

// Playwright sends an upload's files to Chrome in one message. The guest daemon
// (browser.UploadMaxBytes) and the API server (BROWSER_UPLOAD_MAX_BYTES) use the same cap.
export const UPLOAD_MAX_BYTES = 50 * 1024 * 1024;
// The guest daemon (browser.UploadMaxFiles) and the API server (BROWSER_UPLOAD_MAX_FILES) use the same cap.
export const UPLOAD_MAX_FILES = 20;

const MIME_TYPES: Record<string, string> = {
  ".3gp": "video/3gpp",
  ".7z": "application/x-7z-compressed",
  ".aac": "audio/aac",
  ".avi": "video/x-msvideo",
  ".avif": "image/avif",
  ".bmp": "image/bmp",
  ".css": "text/css",
  ".csv": "text/csv",
  ".doc": "application/msword",
  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ".eml": "message/rfc822",
  ".epub": "application/epub+zip",
  ".flac": "audio/flac",
  ".gif": "image/gif",
  ".gz": "application/gzip",
  ".heic": "image/heic",
  ".htm": "text/html",
  ".html": "text/html",
  ".ico": "image/x-icon",
  ".ics": "text/calendar",
  ".jpeg": "image/jpeg",
  ".jpg": "image/jpeg",
  ".js": "text/javascript",
  ".json": "application/json",
  ".m4a": "audio/mp4",
  ".m4v": "video/mp4",
  ".md": "text/markdown",
  ".mkv": "video/x-matroska",
  ".mov": "video/quicktime",
  ".mp3": "audio/mpeg",
  ".mp4": "video/mp4",
  ".mpeg": "video/mpeg",
  ".mpg": "video/mpeg",
  ".odp": "application/vnd.oasis.opendocument.presentation",
  ".ods": "application/vnd.oasis.opendocument.spreadsheet",
  ".odt": "application/vnd.oasis.opendocument.text",
  ".oga": "audio/ogg",
  ".ogg": "audio/ogg",
  ".ogv": "video/ogg",
  ".opus": "audio/opus",
  ".pdf": "application/pdf",
  ".png": "image/png",
  ".ppt": "application/vnd.ms-powerpoint",
  ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  ".rtf": "application/rtf",
  ".svg": "image/svg+xml",
  ".tar": "application/x-tar",
  ".tif": "image/tiff",
  ".tiff": "image/tiff",
  ".tsv": "text/tab-separated-values",
  ".txt": "text/plain",
  ".vtt": "text/vtt",
  ".wav": "audio/wav",
  ".weba": "audio/webm",
  ".webm": "video/webm",
  ".webp": "image/webp",
  ".xls": "application/vnd.ms-excel",
  ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  ".xml": "application/xml",
  ".yaml": "application/yaml",
  ".yml": "application/yaml",
  ".zip": "application/zip",
};

export type UploadFile = { readonly name: string; readonly mimeType: string; readonly buffer: Buffer };

const stagedOutside = (path: string) =>
  new OperationError(
    "invalid_argument",
    `${path.slice(0, MAX_ECHO_CHARS)} is not a file that the sandbox staged for an upload. Pass the chat's file paths.`,
  );

export type StagedUpload = { readonly files: Array<UploadFile>; readonly remove: () => Promise<void> };

/**
 * Reads the files of an upload. The browser user never opens a chat file: the guest daemon copies
 * the chat's files into a new folder in the chat's folder of `uploadsRoot` (BrowserStageUpload),
 * and passes their paths. Only a stage of `chatId` goes to that chat's page. Each one is used once:
 * the caller calls `remove` when the page took the files. A read that fails removes the stages at
 * once. A stage that is not removed stays until the daemon removes it after 10 minutes, so an
 * answer that the service refuses can be sent again with the same paths.
 */
export const readStagedFiles = async (
  uploadsRoot: string,
  chatId: string,
  paths: ReadonlyArray<string>,
): Promise<StagedUpload> => {
  const realRoot = await NodeFSP.realpath(uploadsRoot).catch(() => uploadsRoot);
  // The daemon stages a chat's files in <uploads root>/<chat>/<stage>/<n>/<name>.
  const chatRoot = NodePath.join(realRoot, chatId);
  const stages = new Set<string>();
  const files: Array<UploadFile> = [];
  let total = 0;
  const remove = async () => {
    for (const stage of stages) await NodeFSP.rm(stage, { recursive: true, force: true }).catch(() => {});
  };
  // Every file is open before the first read: the daemon can remove an old stage at any time, and
  // an open file keeps its bytes. So an answer that started reads all its files or none.
  const opened: Array<{ path: string; handle: NodeFSP.FileHandle; size: number }> = [];
  if (paths.length > UPLOAD_MAX_FILES)
    throw new OperationError("invalid_argument", `One upload may hold at most ${UPLOAD_MAX_FILES} files.`);
  try {
    for (const path of paths) {
      const relative = NodePath.isAbsolute(path) ? NodePath.relative(realRoot, path) : "";
      if (relative === "" || relative.startsWith("..") || NodePath.isAbsolute(relative)) throw stagedOutside(path);
      const [stagedFor, stage, ...rest] = relative.split(NodePath.sep);
      if (stage === undefined || rest.length === 0) throw stagedOutside(path);
      if (stagedFor !== chatId)
        throw new OperationError(
          "invalid_argument",
          `${path.slice(0, MAX_ECHO_CHARS)} was staged for another chat. Pass this chat's file paths.`,
        );
      stages.add(NodePath.join(chatRoot, stage));
      // O_NOFOLLOW and O_NONBLOCK: a link or a FIFO in place of the file fails.
      const handle = await NodeFSP.open(
        path,
        NodeFS.constants.O_RDONLY | NodeFS.constants.O_NONBLOCK | NodeFS.constants.O_NOFOLLOW,
      ).catch((error: unknown) => {
        if (isMissing(error))
          throw new OperationError("invalid_argument", `${path.slice(0, MAX_ECHO_CHARS)} is gone: each staged file is used once.`);
        if ((error as NodeJS.ErrnoException).code === "ELOOP") throw stagedOutside(path);
        throw error;
      });
      opened.push({ path, handle, size: 0 });
      const stat = await handle.stat();
      if (!stat.isFile() || !isWithin(chatRoot, await realPathOf(handle))) throw stagedOutside(path);
      opened[opened.length - 1]!.size = stat.size;
      total += stat.size;
      if (total > UPLOAD_MAX_BYTES)
        throw new OperationError("invalid_argument", `One upload may hold at most ${UPLOAD_MAX_BYTES >> 20} MiB.`);
    }
    for (const { path, handle, size } of opened) {
      // At most the checked size: a file that grows meanwhile is cut.
      const buffer = Buffer.alloc(size);
      const { bytesRead } = await handle.read(buffer, 0, size, 0);
      const name = NodePath.basename(path);
      files.push({
        name,
        mimeType: MIME_TYPES[NodePath.extname(name).toLowerCase()] ?? "application/octet-stream",
        buffer: buffer.subarray(0, bytesRead),
      });
    }
  } catch (error) {
    await remove();
    throw error;
  } finally {
    for (const { handle } of opened) await handle.close().catch(() => {});
  }
  return { files, remove };
};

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

/**
 * Saves a download as a new file in the chat's downloads folder `dir` and returns its name, which
 * the viewer then uses to find it. The bytes go only through the opened file: the chat can put a
 * link where `dir` was. The chat can also move the folder and put another in its place while the
 * bytes are written, so the name must still find this file at the end; else the file is emptied
 * and the save fails, and no viewer hears of a name that is missing or names another file. A save
 * that fails removes its file when the folder did not move, so the name is free again.
 */
export const saveDownloadFile = async (
  dir: string,
  expectedDir: string,
  suggested: string,
  openSource: () => Parameters<NodeFSP.FileHandle["writeFile"]>[0],
): Promise<string> => {
  const reserved = await reserveUniqueFile(dir, suggested, expectedDir);
  // Opened only after the name is reserved, and always closed: an open stream keeps its file.
  let source: Parameters<NodeFSP.FileHandle["writeFile"]>[0] | undefined;
  try {
    await reserved.handle.chmod(0o644);
    source = openSource();
    await reserved.handle.writeFile(source);
    const [mine, found] = await Promise.all([
      reserved.handle.stat(),
      NodeFSP.stat(NodePath.join(dir, reserved.name)).catch(() => null),
    ]);
    if (found === null || found.dev !== mine.dev || found.ino !== mine.ino)
      throw new Error("The downloads folder moved while the file was saved.");
    return reserved.name;
  } catch (error) {
    // Emptied through the handle: a removal by path can follow a link that the chat put there.
    await reserved.handle.truncate(0).catch(() => {});
    // The name is free again only if it still finds this file in the downloads folder. A moved
    // folder keeps the empty file.
    await realPathOf(reserved.handle)
      .then(async (real) => {
        if (NodePath.dirname(real) === expectedDir) await removeOwnFile(reserved.handle, real);
      })
      .catch(() => {});
    throw error;
  } finally {
    if (source instanceof NodeStream.Readable) source.destroy();
    await reserved.handle.close().catch(() => {});
  }
};
