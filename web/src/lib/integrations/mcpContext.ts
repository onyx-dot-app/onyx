import type {
  McpPromptMessage,
  McpPromptResult,
  McpResourceRead,
} from "@/lib/integrations/types";

function base64ToBytes(data: string): Uint8Array<ArrayBuffer> {
  const binary = atob(data.replace(/\s/g, ""));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

function contentFile(
  fileName: string,
  mimeType: string | null,
  text: string | null,
  data: string | null
): File | null {
  if (text !== null) {
    return new File([text], fileName, { type: mimeType ?? "text/plain" });
  }
  if (data !== null) {
    return new File([base64ToBytes(data)], fileName, {
      type: mimeType ?? "application/octet-stream",
    });
  }
  return null;
}

const UNTYPED_MEDIA_TYPE = "application/octet-stream";

/** The files that chat can attach, and the names of untyped binary files,
 * which an upload refuses as an unsupported type. */
export function splitAttachable(files: File[]): {
  attachable: File[];
  untyped: string[];
} {
  const attachable: File[] = [];
  const untyped: string[] = [];
  for (const file of files) {
    const dot = file.name.lastIndexOf(".");
    const extension = dot > 0 ? file.name.slice(dot + 1).toLowerCase() : "";
    if (
      file.type === UNTYPED_MEDIA_TYPE &&
      (extension === "" || extension === "bin")
    ) {
      untyped.push(file.name);
    } else {
      attachable.push(file);
    }
  }
  return { attachable, untyped };
}

/** Each part of a resource as a file to attach, as an upload would be. */
export function resourceFiles(read: McpResourceRead): File[] {
  return read.contents.flatMap((part) => {
    const file = contentFile(
      part.file_name,
      part.mime_type,
      part.text,
      part.blob
    );
    return file ? [file] : [];
  });
}

/** What a prompt adds to the composer. */
export interface PromptInsert {
  /** The message text. */
  text: string;
  /** Embedded content, attached as files. */
  files: File[];
  /** Resources the prompt links to, to read and attach. */
  linkedUris: string[];
}

/**
 * The prompt's messages for the composer. Text stays in its order. When the
 * prompt has assistant messages too, each text starts with its role, so the
 * roles stay visible in the one message that the user sends.
 */
export function promptInsert(
  result: McpPromptResult,
  roleLabel: (role: McpPromptMessage["role"]) => string
): PromptInsert {
  const labelRoles = result.messages.some((message) => message.role !== "user");
  const texts: string[] = [];
  const files: File[] = [];
  const linkedUris: string[] = [];
  for (const message of result.messages) {
    if (message.type === "text" && message.text) {
      texts.push(
        labelRoles
          ? `${roleLabel(message.role)}\n${message.text}`
          : message.text
      );
    } else if (message.type === "file" && message.file_name) {
      const file = contentFile(
        message.file_name,
        message.mime_type,
        message.text,
        message.data
      );
      if (file) files.push(file);
    } else if (message.type === "resource_link" && message.uri) {
      linkedUris.push(message.uri);
    }
  }
  return { text: texts.join("\n\n"), files, linkedUris };
}
