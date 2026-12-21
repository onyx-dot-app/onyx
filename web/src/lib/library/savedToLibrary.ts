import {
  isJsonObject,
  readArray,
  readString,
  type JsonValue,
} from "@/lib/json";

/** The tools whose `save_to_library` operation or action puts a chat file in
 * the Library (backend `ManageResults`). */
const SAVE_TOOL_NAMES = new Set(["library_manage_library", "artifact"]);

/** A chat file that a tool call saved to the Library. */
export interface SavedToLibrary {
  /** The Library file, which is the chat file's artifact. */
  id: string;
  /** The name that the save gave the file. */
  name: string;
}

function parsed(data: JsonValue | undefined): JsonValue | undefined {
  if (typeof data !== "string") return data;
  try {
    const value: JsonValue = JSON.parse(data);
    return value;
  } catch {
    return undefined;
  }
}

/**
 * The files that the result `data` of a `toolName` call saved to the
 * Library: its successful `save_to_library` results. Empty for another tool
 * or result. The tool sends its result as JSON text.
 */
export function filesSavedToLibrary(
  toolName: string | null | undefined,
  data: JsonValue | undefined
): SavedToLibrary[] {
  if (!toolName || !SAVE_TOOL_NAMES.has(toolName)) return [];
  const result = parsed(data);
  if (!isJsonObject(result)) return [];
  const saved: SavedToLibrary[] = [];
  for (const entry of readArray(result, "results") ?? []) {
    if (!isJsonObject(entry) || entry.operation !== "save_to_library") continue;
    if (entry.ok !== true) continue;
    const id = readString(entry, "library_file_id");
    if (id) saved.push({ id, name: readString(entry, "file_name") ?? "" });
  }
  return saved;
}
