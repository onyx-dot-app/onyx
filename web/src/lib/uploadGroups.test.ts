import { submitFiles } from "@/lib/connectors/svc";
import { stageEditFiles } from "@/lib/connectors/edit/svc";
import { groupConnectorFiles } from "@/lib/uploadGroups";

const textFiles = (count: number) =>
  Array.from({ length: count }, (_, i) => new File(["x"], `${i}.txt`));

/** Answers each upload with its file names, and a new metadata file for a zip.
 * Request `failAt` (from 1) is refused. */
function mockUploads(failAt?: number): { uploads: FormData[]; urls: string[] } {
  const uploads: FormData[] = [];
  const urls: string[] = [];
  jest.spyOn(global, "fetch").mockImplementation(async (url, init) => {
    urls.push(String(url));
    if (!(init?.body instanceof FormData)) return Response.json({ id: 7 });
    uploads.push(init.body);
    if (uploads.length === failAt)
      return Response.json({ detail: "The disk is full." }, { status: 507 });
    const names = init.body.getAll("files").map((file) => (file as File).name);
    return Response.json({
      file_paths: names.map((name) => `id-${name}`),
      file_names: names,
      zip_metadata_file_id: names.includes("a.zip")
        ? "metadata"
        : init.body.get("draft_zip_metadata_file_id"),
    });
  });
  return { uploads, urls };
}

const uploadSizes = (uploads: FormData[]) =>
  uploads.map((body) => body.getAll("files").length);

afterEach(() => jest.restoreAllMocks());

describe("a file connector with more files than one request takes", () => {
  it("uploads in groups, zip files first, then creates one connector", async () => {
    const { uploads } = mockUploads();
    const files = [...textFiles(1500), new File(["z"], "a.zip")];

    await submitFiles(files, "Files", "public");

    expect(uploadSizes(uploads)).toEqual([1000, 501]);
    const creates = jest
      .mocked(global.fetch)
      .mock.calls.filter(([url]) => url === "/api/manage/admin/connector");
    expect(creates).toHaveLength(1);
    const config = JSON.parse(
      String(creates[0]?.[1]?.body)
    ).connector_specific_config;
    expect(config.file_locations).toHaveLength(1501);
    expect(config.file_names[0]).toBe("a.zip");
    expect(config.zip_metadata_file_id).toBe("metadata");
  });

  it("creates no connector when a later group fails", async () => {
    const { uploads, urls } = mockUploads(2);

    await expect(
      submitFiles(textFiles(2500), "Files", "public")
    ).rejects.toThrow("The disk is full.");

    expect(uploadSizes(uploads)).toEqual([1000, 1000]);
    expect(new Set(urls)).toEqual(
      new Set(["/api/manage/admin/connector/file/upload"])
    );
  });
});

it("sends two zip files together when gzip and EPUB files come first", () => {
  const others = Array.from({ length: 999 }, (_, i) =>
    i % 2
      ? new File(["x"], `${i}.gz`, { type: "application/gzip" })
      : new File(["x"], `${i}.epub`, { type: "application/epub+zip" })
  );
  const [first] = groupConnectorFiles([
    ...others,
    new File(["z"], "a.zip"),
    new File(["z"], "b", { type: "application/x-zip-compressed" }),
  ]);
  expect(first?.slice(0, 2).map((file) => file.name)).toEqual(["a.zip", "b"]);
});

it("creates a connector from a zip with 200,000 files", async () => {
  const { urls } = mockUploads();
  const answer = jest.mocked(global.fetch).getMockImplementation()!;
  const ids = Array.from({ length: 200_000 }, (_, i) => `id-${i}`);
  jest
    .mocked(global.fetch)
    .mockImplementation(async (url, init) =>
      init?.body instanceof FormData
        ? Response.json({ file_paths: ids, file_names: ids })
        : answer(url, init)
    );
  const zip = [new File(["z"], "a.zip")];

  await submitFiles(zip, "Files", "public");
  expect(urls).toContain("/api/manage/admin/connector");
  expect((await stageEditFiles(3, zip, null)).file_paths).toHaveLength(200_000);
});

it("stages an edit in groups that share the zip metadata", async () => {
  const { uploads } = mockUploads();

  const staged = await stageEditFiles(
    3,
    [...textFiles(1000), new File(["z"], "a.zip")],
    "draft"
  );

  expect(uploadSizes(uploads)).toEqual([1000, 1]);
  expect(uploads.map((body) => body.get("draft_zip_metadata_file_id"))).toEqual(
    ["draft", "metadata"]
  );
  expect(staged.file_paths).toHaveLength(1001);
  expect(staged.zip_metadata_file_id).toBe("metadata");
});
