import { render, screen, waitFor } from "@tests/setup/test-utils";
import { fileResponse } from "@tests/setup/fileResponse";
import { fetchChatFile } from "@/lib/chat/svc";
import {
  FileThumbnail,
  LazyFileThumbnail,
  type FileThumbnailFile,
} from "@/sections/file-preview/FileThumbnail";

jest.mock("@/lib/chat/svc", () => ({
  ...jest.requireActual("@/lib/chat/svc"),
  fetchChatFile: jest.fn(),
}));

afterEach(() => {
  jest.restoreAllMocks();
});

function observeAllInView() {
  jest.spyOn(global, "IntersectionObserver").mockImplementation(
    (callback) =>
      ({
        observe: (target: Element) =>
          callback(
            [
              {
                isIntersecting: true,
                target,
              } as unknown as IntersectionObserverEntry,
            ],
            {} as IntersectionObserver
          ),
        unobserve: () => undefined,
        disconnect: () => undefined,
        takeRecords: () => [],
      }) as unknown as IntersectionObserver
  );
}

const ICON = <span data-testid="type-icon" />;

function pdf(overrides: Partial<FileThumbnailFile> = {}): FileThumbnailFile {
  return {
    fileId: "file-1",
    name: "report.pdf",
    mimeType: "application/pdf",
    size: 1024,
    ...overrides,
  };
}

test("a host's kind draws what it loads once the frame nears the view", async () => {
  observeAllInView();
  const load = jest.fn(async () => "first page");
  render(
    <FileThumbnail
      file={pdf()}
      fallback={ICON}
      renderKind={(file) =>
        file.name.endsWith(".pdf") ? (
          <LazyFileThumbnail
            swrKey="host-thumbnail:file-1"
            load={load}
            render={(text) => <p>{text}</p>}
            fallback={ICON}
          />
        ) : null
      }
    />
  );

  expect(await screen.findByText("first page")).toBeInTheDocument();
  expect(load).toHaveBeenCalledTimes(1);
  expect(fetchChatFile).not.toHaveBeenCalled();
});

test("a stored thumbnail wins over a host's kind", () => {
  const renderKind = jest.fn(() => <p>host</p>);
  const view = render(
    <FileThumbnail
      file={pdf({ thumbnailFileId: "thumb-1" })}
      fallback={ICON}
      renderKind={renderKind}
    />
  );

  expect(view.container.querySelector("img")).toHaveAttribute(
    "src",
    "/api/chat/file/thumb-1"
  );
  expect(renderKind).not.toHaveBeenCalled();
});

test("a failed host load shows the fallback", async () => {
  observeAllInView();
  render(
    <LazyFileThumbnail
      swrKey="host-thumbnail:broken"
      load={() => Promise.reject(new Error("offline"))}
      render={() => <p>never</p>}
      fallback={ICON}
    />
  );

  await waitFor(() => expect(screen.getByTestId("type-icon")).toBeVisible());
  expect(screen.queryByText("never")).toBeNull();
});

test("a file with no thumbnail kind shows the fallback and loads nothing", () => {
  render(
    <FileThumbnail
      file={pdf({ name: "archive.zip", mimeType: "application/zip" })}
      fallback={ICON}
    />
  );

  expect(screen.getByTestId("type-icon")).toBeInTheDocument();
  expect(fetchChatFile).not.toHaveBeenCalled();
});

test("a markdown file shows its start", async () => {
  observeAllInView();
  jest
    .mocked(fetchChatFile)
    .mockResolvedValue(
      fileResponse("# Plan\n\nShip.", "text/markdown", "a.md")
    );
  const view = render(
    <FileThumbnail
      file={pdf({ fileId: "file-md", name: "a.md", mimeType: "text/markdown" })}
      fallback={ICON}
    />
  );

  await waitFor(() =>
    expect(view.container.querySelector("h1")).toHaveTextContent("Plan")
  );
});
