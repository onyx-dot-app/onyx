import {
  promptInsert,
  resourceFiles,
  splitAttachable,
} from "@/lib/integrations/mcpContext";
import type {
  McpPromptMessage,
  McpPromptResult,
} from "@/lib/integrations/types";

function message(fields: Partial<McpPromptMessage>): McpPromptMessage {
  return {
    role: "user",
    type: "text",
    text: null,
    data: null,
    uri: null,
    name: null,
    mime_type: null,
    file_name: null,
    ...fields,
  };
}

function prompt(messages: McpPromptMessage[]): McpPromptResult {
  return {
    integration_id: 1,
    integration_name: "Server",
    description: null,
    messages,
  };
}

const roleLabel = (role: McpPromptMessage["role"]) =>
  role === "user" ? "User:" : "Assistant:";

describe("promptInsert", () => {
  it("joins user text without role labels", () => {
    const inserted = promptInsert(
      prompt([message({ text: "First." }), message({ text: "Second." })]),
      roleLabel
    );
    expect(inserted.text).toBe("First.\n\nSecond.");
    expect(inserted.files).toEqual([]);
  });

  it("labels each text when the prompt has assistant messages", () => {
    const inserted = promptInsert(
      prompt([
        message({ text: "Review this." }),
        message({ role: "assistant", text: "I will review it." }),
      ]),
      roleLabel
    );
    expect(inserted.text).toBe(
      "User:\nReview this.\n\nAssistant:\nI will review it."
    );
  });

  it("attaches embedded content and collects resource links", async () => {
    const inserted = promptInsert(
      prompt([
        message({
          type: "file",
          text: "Resource body",
          mime_type: "text/plain",
          file_name: "5.txt",
        }),
        message({
          type: "file",
          data: btoa("PNG"),
          mime_type: "image/png",
          file_name: "p-1.png",
        }),
        message({ type: "resource_link", uri: "docs://guide" }),
      ]),
      roleLabel
    );
    expect(inserted.text).toBe("");
    expect(inserted.files.map((file) => [file.name, file.type])).toEqual([
      ["5.txt", "text/plain"],
      ["p-1.png", "image/png"],
    ]);
    expect(await inserted.files[0]!.text()).toBe("Resource body");
    expect(await inserted.files[1]!.text()).toBe("PNG");
    expect(inserted.linkedUris).toEqual(["docs://guide"]);
  });
});

describe("resourceFiles", () => {
  it("makes a file of each text or blob part", async () => {
    const files = resourceFiles({
      integration_id: 1,
      integration_name: "Server",
      uri: "notes://readme",
      contents: [
        {
          uri: "notes://readme",
          mime_type: "text/markdown",
          file_name: "readme.md",
          text: "# Readme",
          blob: null,
        },
        {
          uri: "images://pixel",
          mime_type: null,
          file_name: "pixel",
          text: null,
          blob: btoa("raw\u0001bytes"),
        },
      ],
    });
    expect(files.map((file) => [file.name, file.type])).toEqual([
      ["readme.md", "text/markdown"],
      ["pixel", "application/octet-stream"],
    ]);
    expect(await files[0]!.text()).toBe("# Readme");
    expect(new Uint8Array(await files[1]!.arrayBuffer())).toEqual(
      new Uint8Array([..."raw\u0001bytes"].map((c) => c.charCodeAt(0)))
    );
  });
});

describe("splitAttachable", () => {
  it("keeps untyped binary files out of the upload", () => {
    const files = resourceFiles({
      integration_id: 1,
      integration_name: "Server",
      uri: "docs://raw",
      contents: [
        {
          uri: "docs://raw",
          mime_type: null,
          file_name: "raw.bin",
          text: null,
          blob: "AAE=",
        },
        {
          uri: "docs://report",
          mime_type: "application/octet-stream",
          file_name: "report.pdf",
          text: null,
          blob: "AAE=",
        },
        {
          uri: "docs://notes",
          mime_type: null,
          file_name: "notes",
          text: "Notes.",
          blob: null,
        },
      ],
    });

    const { attachable, untyped } = splitAttachable(files);

    expect(untyped).toEqual(["raw.bin"]);
    // A known extension still uploads, and text has a type.
    expect(attachable.map((file) => file.name)).toEqual([
      "report.pdf",
      "notes",
    ]);
  });
});
