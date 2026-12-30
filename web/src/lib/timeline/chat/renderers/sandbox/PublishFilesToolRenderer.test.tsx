import { render, screen, within } from "@tests/setup/test-utils";
import type { PublishedPageVersion } from "@onyx-ai/shared/api";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  PacketType,
  type PublishedFile,
  type PublishFilesToolPacket,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { PublishFilesToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/PublishFilesToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };
const PAGE_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const PAGE: PublishedPageVersion = {
  page_id: PAGE_ID,
  name: "dashboard.html",
  title: "Sales dashboard",
  version_number: 4,
  // The card links to the app's own path, whatever the server names.
  url: `https://other.example/artifacts/${PAGE_ID}`,
};
const FILE: PublishedFile = {
  file_id: "file-1",
  name: "dashboard.html",
  title: "Sales dashboard",
  path: "/w/dashboard.html",
  display_path: "dashboard.html",
  size: 12,
  mime_type: "text/html",
  artifact_id: PAGE_ID,
  version: 4,
  thumbnail_file_id: null,
};

function published(end: {
  files?: PublishedFile[];
  page?: PublishedPageVersion | null;
  error?: string | null;
}): PublishFilesToolPacket[] {
  return [
    {
      placement,
      obj: {
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: "pages/dashboard.html", title: "Sales dashboard" }],
        description: null,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.PUBLISH_FILES_END,
        files: end.files ?? [],
        page: end.page,
        error: end.error ?? null,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
}

function renderCard(packets: PublishFilesToolPacket[]) {
  render(
    <PublishFilesToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={jest.fn()}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen
    >
      {(results) => (
        <div>
          <span data-testid="status">
            {toPlainString(results[0]?.status ?? "")}
          </span>
          <div data-testid="content">{results[0]?.content}</div>
        </div>
      )}
    </PublishFilesToolRenderer>
  );
  return {
    status: screen.getByTestId("status").textContent,
    content: within(screen.getByTestId("content")),
  };
}

test("an editor's publish, which has no file, shows the page's name, version and link", () => {
  const { status, content } = renderCard(published({ files: [], page: PAGE }));

  expect(status).toBe("Published version 4 of Sales dashboard");
  const open = content.getByRole("link", { name: "Open artifact" });
  expect(open).toHaveAttribute("href", `/artifacts/${PAGE_ID}`);
  // A new tab, so the chat stays open.
  expect(open).toHaveAttribute("target", "_blank");
});

test("a page without a title goes by its file name", () => {
  const { status } = renderCard(
    published({ files: [], page: { ...PAGE, title: null } })
  );
  expect(status).toBe("Published version 4 of dashboard.html");
});

test("the owner's publish of a page shows the file and the page", () => {
  const { status, content } = renderCard(
    published({ files: [FILE], page: PAGE })
  );

  expect(status).toBe("Published version 4 of Sales dashboard");
  expect(content.getByText("Sales dashboard")).toBeVisible();
  expect(content.getByRole("link", { name: "Open artifact" })).toBeVisible();
});

test("a publish of a chat file, with no page, reads as before", () => {
  const { status, content } = renderCard(published({ files: [FILE] }));

  expect(status).toBe("Published Sales dashboard");
  expect(content.queryByRole("link", { name: "Open artifact" })).toBeNull();
});

test("a page publish that failed shows no page", () => {
  const { status, content } = renderCard(
    published({
      files: [],
      page: null,
      error:
        "The page is gone, or you can no longer edit it; nothing was published",
    })
  );

  expect(status).toBe("Could not publish Sales dashboard");
  expect(content.queryByRole("link", { name: "Open artifact" })).toBeNull();
  expect(
    content.getByText(
      "The page is gone, or you can no longer edit it; nothing was published"
    )
  ).toBeVisible();
});
