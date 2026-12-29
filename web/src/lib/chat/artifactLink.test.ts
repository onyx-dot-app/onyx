import fs from "fs";
import path from "path";
import {
  artifactLinkDestination,
  parseArtifactLink,
  parseVmLink,
} from "@/lib/chat/artifactLink";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import { LIVE_FILE } from "@/lib/library/live/testUtils";

// The links that both the backend parser (artifact_url's reader) and
// parseArtifactLink read: each with its artifact and version, or null for one
// that they refuse.
interface ArtifactLinkExample {
  link: string;
  artifact_id: string | null;
  version: number | null;
}
const ARTIFACT_LINKS: ArtifactLinkExample[] = JSON.parse(
  fs.readFileSync(
    path.resolve(
      __dirname,
      "../../../../backend/tests/unit/onyx/tools/sandbox/artifact_links.json"
    ),
    "utf8"
  )
);

describe("parseArtifactLink", () => {
  test.each(ARTIFACT_LINKS)("reads $link", ({ link, artifact_id, version }) => {
    expect(parseArtifactLink(link)).toEqual(
      artifact_id === null ? null : { artifactId: artifact_id, version }
    );
  });
});

describe("parseVmLink", () => {
  const chat = "0b6c0d2e-3f4a-4b5c-8d9e-0f1a2b3c4d5e";
  const other = "11111111-2222-4333-8444-555555555555";

  test("reads a path in a chat's workspace, with that chat", () => {
    const href = `/home/onyx/workspaces/${other}/out/report.pdf`;
    expect(parseVmLink(href, chat, false)).toEqual({
      chatSessionId: other,
      path: href,
    });
  });

  test("reads a bare relative path in the current chat", () => {
    expect(parseVmLink("out/chart.png", chat, true)).toEqual({
      chatSessionId: chat,
      path: "out/chart.png",
    });
  });

  test("refuses a relative path with no chat, and other links", () => {
    expect(parseVmLink("out/chart.png", null, true)).toBeNull();
    expect(parseVmLink("/etc/passwd", chat, false)).toBeNull();
    expect(parseVmLink("https://example.com/a.pdf", chat, false)).toBeNull();
  });
});

describe("artifactLinkDestination", () => {
  const ID = "5b1d2c3e-0000-4000-8000-000000000000";
  const FILE: ChatArtifactFile = {
    file_id: "report-v1",
    name: "report.md",
    title: null,
    path: "/outputs/report.md",
    display_path: "report.md",
    size: 1,
    mime_type: "text/markdown",
    artifact_id: ID,
    version: 2,
    thumbnail_file_id: null,
    chat_id: "chat-1",
    access: "owner",
    library: null,
  };
  const V2 = { artifactId: ID, version: 2 };

  test.each<[string, ChatArtifactFile | null, object]>([
    [
      "a file in the viewer's Library goes to its file page",
      { ...FILE, access: "chat_reader", library: LIVE_FILE },
      { kind: "library", href: `/app/library/files/${ID}?version=2` },
    ],
    [
      "the owner goes to the owning chat",
      FILE,
      {
        kind: "chat",
        href: `/app?chatId=chat-1&artifactId=${ID}&artifactVersion=2`,
      },
    ],
    [
      "a reader of the chat goes to its shared view",
      { ...FILE, access: "chat_reader" },
      {
        kind: "shared",
        href: `/app?sharedChatId=chat-1&artifactId=${ID}&artifactVersion=2`,
      },
    ],
    [
      "a user who may open only the version sees the file alone",
      { ...FILE, access: "file_only", chat_id: null },
      { kind: "fileOnly" },
    ],
    ["a failed read is unavailable", null, { kind: "unavailable" }],
  ])("%s", (_, file, destination) => {
    expect(artifactLinkDestination(file, V2)).toEqual(destination);
  });

  test("a version the file page cannot open does not go to the Library", () => {
    expect(
      artifactLinkDestination(
        { ...FILE, library: LIVE_FILE },
        { artifactId: ID, version: 0 }
      ).kind
    ).toBe("chat");
  });
});
