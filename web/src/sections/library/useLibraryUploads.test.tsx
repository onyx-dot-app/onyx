import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { FetchError } from "@/lib/fetcher";
import { LIBRARY_UPLOAD_CONCURRENCY } from "@/lib/library/constants";
import type {
  LibraryFileView,
  LibraryVersionView,
  OnConflict,
  UploadOutcome,
} from "@/lib/library/types";
import {
  LibraryUploadsProvider,
  useLibraryUploads,
} from "@/sections/library/useLibraryUploads";

const mockUpload = jest.fn();
const mockUploadVersion = jest.fn();
const mockRevalidate = jest.fn();
jest.mock("@/lib/library/api", () => ({
  uploadLibraryFile: (...args: unknown[]) => mockUpload(...args),
  uploadNewVersion: (...args: unknown[]) => mockUploadVersion(...args),
  revalidateLibrary: (...args: unknown[]) => mockRevalidate(...args),
}));

function fileView(id: string, name: string, version = 1): LibraryFileView {
  return {
    id,
    name,
    folder_id: "folder",
    newest_version: version,
    file_id: `stored-${id}`,
    size: 10,
    mime_type: "text/plain",
    updated_at: "2026-11-01T12:00:00Z",
    searchable: true,
    breadcrumb: [],
    origin_chat_id: null,
    origin_chat_owned: false,
  };
}

/** The 409 of a version upload that named an older version. */
function staleError(
  current: LibraryFileView,
  newest: LibraryVersionView | null = null
): FetchError {
  return new FetchError("The file changed since you opened it", 409, {
    error_code: "CONFLICT",
    detail: "The file changed since you opened it",
    current_version: current.newest_version,
    current,
    newest,
  });
}

interface HarnessProps {
  files: File[];
}

function Starter({ files }: HarnessProps) {
  const uploads = useLibraryUploads();
  return (
    <button type="button" onClick={() => uploads.upload("folder", files)}>
      start
    </button>
  );
}

function Harness({ files }: HarnessProps) {
  return (
    <LibraryUploadsProvider>
      <Starter files={files} />
    </LibraryUploadsProvider>
  );
}

function textFile(name: string): File {
  return new File(["hello"], name, { type: "text/plain" });
}

beforeEach(() => {
  mockUpload.mockReset();
  mockUploadVersion.mockReset();
  mockRevalidate.mockReset();
  mockRevalidate.mockResolvedValue([]);
});

test("keeps both after a name clash and shows the new name", async () => {
  mockUpload.mockImplementation(
    async (_: string, file: File, onConflict: OnConflict) => {
      const outcome: UploadOutcome =
        onConflict === "ask"
          ? { status: "name_taken", existing: fileView("old", file.name) }
          : { status: "uploaded", file: fileView("new", "notes (2).txt") };
      return outcome;
    }
  );
  const user = setupUser();
  render(<Harness files={[textFile("notes.txt")]} />);

  await user.click(screen.getByRole("button", { name: "start" }));
  await user.click(await screen.findByRole("button", { name: "Keep both" }));

  expect(await screen.findByText("Uploaded as notes (2).txt")).toBeVisible();
  expect(mockUpload).toHaveBeenLastCalledWith(
    "folder",
    expect.any(File),
    "keep_both",
    expect.anything()
  );
  // Uploads that end close together refresh once, a moment later.
  await waitFor(() => expect(mockRevalidate).toHaveBeenCalledWith(["new"]));
});

test("applies one choice to every clash of the batch", async () => {
  mockUpload.mockImplementation(async (_: string, file: File) => {
    const outcome: UploadOutcome = {
      status: "name_taken",
      existing: fileView(`old-${file.name}`, file.name, 3),
    };
    return outcome;
  });
  mockUploadVersion.mockImplementation(async (fileId: string, file: File) => {
    const outcome: UploadOutcome = {
      status: "uploaded",
      file: fileView(fileId, file.name, 4),
    };
    return outcome;
  });
  const user = setupUser();
  render(<Harness files={[textFile("a.txt"), textFile("b.txt")]} />);

  await user.click(screen.getByRole("button", { name: "start" }));
  await user.click(await screen.findByLabelText("Apply to all"));
  await user.click(screen.getByRole("button", { name: "Replace" }));

  await waitFor(() =>
    expect(screen.getAllByText("Added as a new version")).toHaveLength(2)
  );
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  // Each file gets a version of its own clashing file.
  expect(mockUploadVersion).toHaveBeenCalledWith(
    "old-a.txt",
    expect.any(File),
    3,
    expect.anything()
  );
  expect(mockUploadVersion).toHaveBeenCalledWith(
    "old-b.txt",
    expect.any(File),
    3,
    expect.anything()
  );
  expect(mockUpload).toHaveBeenCalledTimes(2);
});

test("a stale Replace asks again and replaces the new version", async () => {
  mockUpload.mockResolvedValue({
    status: "name_taken",
    existing: fileView("old", "plan.md", 2),
  });
  mockUploadVersion
    .mockRejectedValueOnce(
      staleError(fileView("old", "plan.md", 3), {
        version: 3,
        file_id: "stored-v3",
        size: 10,
        title: null,
        reason: null,
        created_at: "2026-11-02T12:00:00Z",
        created_by: { id: "u2", email: "ada@example.com", name: "Ada" },
        made_by_onyx: false,
        on_behalf_of: null,
        restored_from_version: null,
      })
    )
    .mockResolvedValueOnce({
      status: "uploaded",
      file: fileView("old", "plan.md", 4),
    });
  const user = setupUser();
  render(<Harness files={[textFile("plan.md")]} />);

  await user.click(screen.getByRole("button", { name: "start" }));
  await user.click(await screen.findByRole("button", { name: "Replace" }));

  // PRD 5.2: the name-clash dialog opens again, about v3.
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("Changed since you opened it");
  expect(dialog).toHaveTextContent("It is now v3 by Ada.");
  expect(screen.getByText("Changed since you opened it: v3")).toBeVisible();
  expect(mockUploadVersion).toHaveBeenCalledWith(
    "old",
    expect.any(File),
    2,
    expect.anything()
  );
  // The folder list and the file refresh.
  // Uploads that end close together refresh once, a moment later.
  await waitFor(() => expect(mockRevalidate).toHaveBeenCalledWith(["old"]));

  await user.click(screen.getByRole("button", { name: "Replace" }));

  expect(await screen.findByText("Added as a new version")).toBeVisible();
  expect(mockUploadVersion).toHaveBeenLastCalledWith(
    "old",
    expect.any(File),
    3,
    expect.anything()
  );
  // Replace never asks the folder route to overwrite by name.
  expect(mockUpload).toHaveBeenCalledTimes(1);
});

test("a stale Replace can keep both instead", async () => {
  mockUpload.mockImplementation(
    async (_: string, file: File, onConflict: OnConflict) => {
      const outcome: UploadOutcome =
        onConflict === "ask"
          ? { status: "name_taken", existing: fileView("old", file.name, 2) }
          : { status: "uploaded", file: fileView("new", "plan (2).md") };
      return outcome;
    }
  );
  mockUploadVersion.mockRejectedValue(
    staleError(fileView("old", "plan.md", 3))
  );
  const user = setupUser();
  render(<Harness files={[textFile("plan.md")]} />);

  await user.click(screen.getByRole("button", { name: "start" }));
  await user.click(await screen.findByRole("button", { name: "Replace" }));
  await screen.findByText("Changed since you opened it: v3");
  await user.click(screen.getByRole("button", { name: "Keep both" }));

  expect(await screen.findByText("Uploaded as plan (2).md")).toBeVisible();
  expect(mockUpload).toHaveBeenLastCalledWith(
    "folder",
    expect.any(File),
    "keep_both",
    expect.anything()
  );
});

// Tray title
test("counts only uploaded rows as uploaded in the title", async () => {
  const outcomes: Record<string, UploadOutcome> = {
    "a.txt": { status: "uploaded", file: fileView("a", "a.txt") },
    "b.txt": { status: "uploaded", file: fileView("b", "b (2).txt") },
    "c.exe": { status: "rejected", reason: "Unsupported file type: .exe" },
  };
  mockUpload.mockImplementation(async (_: string, file: File) => {
    const outcome = outcomes[file.name];
    if (!outcome) throw new Error(`unexpected ${file.name}`);
    return outcome;
  });
  const user = setupUser();
  render(
    <Harness
      files={[textFile("a.txt"), textFile("b.txt"), textFile("c.exe")]}
    />
  );

  await user.click(screen.getByRole("button", { name: "start" }));

  expect(await screen.findByText("2 uploaded, 1 refused")).toBeVisible();
});

test("folds the tray when every file went in under its own name", async () => {
  mockUpload.mockResolvedValue({
    status: "uploaded",
    file: fileView("a", "a.txt"),
  });
  const user = setupUser();
  render(<Harness files={[textFile("a.txt")]} />);

  await user.click(screen.getByRole("button", { name: "start" }));

  expect(await screen.findByText("1 uploaded")).toBeVisible();
  await waitFor(() =>
    expect(screen.queryByTestId("library-upload-row")).toBeNull()
  );
  await user.click(screen.getByRole("button", { name: "Expand uploads" }));
  expect(screen.getByTestId("library-upload-row")).toHaveTextContent(
    "Uploaded"
  );
});

test("shows the reason of a refused file and skips junk files", async () => {
  mockUpload.mockResolvedValue({
    status: "rejected",
    reason: "Unsupported file type: .exe",
  });
  const user = setupUser();
  render(<Harness files={[textFile("tool.exe"), textFile(".DS_Store")]} />);

  await user.click(screen.getByRole("button", { name: "start" }));

  expect(await screen.findByText("Unsupported file type: .exe")).toBeVisible();
  expect(mockUpload).toHaveBeenCalledTimes(1);
});

test("refreshes the list after a cancel and closes only when done", async () => {
  mockUpload.mockImplementation(
    (
      _folderId: string,
      _file: File,
      _onConflict: OnConflict,
      options: { signal: AbortSignal }
    ) =>
      new Promise<UploadOutcome>((_resolve, reject) => {
        options.signal.addEventListener("abort", () => {
          const error = new Error("Upload cancelled");
          error.name = "AbortError";
          reject(error);
        });
      })
  );
  const user = setupUser();
  render(<Harness files={[textFile("big.bin")]} />);

  await user.click(screen.getByRole("button", { name: "start" }));
  await screen.findByText("Uploading");
  expect(screen.queryByRole("button", { name: "Close" })).toBeNull();

  await user.click(
    screen.getByRole("button", { name: "Cancel the upload of big.bin" })
  );

  expect(await screen.findByText("Cancelled")).toBeVisible();
  // Uploads that end close together refresh once, a moment later.
  await waitFor(() => expect(mockRevalidate).toHaveBeenCalledWith([]));
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByTestId("library-upload-tray")).toBeNull();
});

test("refreshes the replaced file after a cancel", async () => {
  mockUpload.mockResolvedValue({
    status: "name_taken",
    existing: fileView("old", "plan.md", 2),
  });
  mockUploadVersion.mockImplementation(
    (
      _fileId: string,
      _file: File,
      _version: number,
      options: { signal: AbortSignal }
    ) =>
      new Promise<UploadOutcome>((_resolve, reject) => {
        options.signal.addEventListener("abort", () => {
          const error = new Error("Upload cancelled");
          error.name = "AbortError";
          reject(error);
        });
      })
  );
  const user = setupUser();
  render(<Harness files={[textFile("plan.md")]} />);
  await user.click(screen.getByRole("button", { name: "start" }));
  await user.click(await screen.findByRole("button", { name: "Replace" }));
  await user.click(
    await screen.findByRole("button", { name: "Cancel the upload of plan.md" })
  );

  await waitFor(() => expect(mockRevalidate).toHaveBeenCalledWith(["old"]));
});

test("an unmount stops the uploads, sent and queued", async () => {
  const signals: AbortSignal[] = [];
  mockUpload.mockImplementation(
    (
      _folderId: string,
      _file: File,
      _onConflict: OnConflict,
      { signal }: { signal: AbortSignal }
    ) => {
      signals.push(signal);
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason));
      });
    }
  );
  const files = Array.from({ length: LIBRARY_UPLOAD_CONCURRENCY + 2 }, (_, i) =>
    textFile(`${i}.txt`)
  );
  const user = setupUser();
  const { unmount } = render(<Harness files={files} />, {
    reactStrictMode: true,
  });
  await user.click(screen.getByRole("button", { name: "start" }));
  expect(signals).toHaveLength(LIBRARY_UPLOAD_CONCURRENCY);

  await act(async () => unmount());
  expect(signals.map((signal) => signal.aborted)).toEqual(
    signals.map(() => true)
  );
  expect(mockUpload).toHaveBeenCalledTimes(LIBRARY_UPLOAD_CONCURRENCY);
});
