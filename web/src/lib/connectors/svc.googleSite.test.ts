import { FetchError } from "@/lib/fetcher";
import { submitGoogleSite } from "@/lib/connectors/svc";

it("retains the selected private access when linking Google Sites credentials", async () => {
  const fetchMock = jest.spyOn(global, "fetch").mockResolvedValue({
    ok: true,
    json: async () => ({ id: 7, file_paths: ["site.zip"] }),
  } as Response);
  await submitGoogleSite(
    [],
    "https://example.com",
    60,
    60,
    new Date().toISOString(),
    "private",
    []
  );
  const call = fetchMock.mock.calls.find(([url]) =>
    String(url).includes("/credential/")
  );
  expect(call).toBeDefined();
  expect(JSON.parse(String(call?.[1]?.body))).toEqual(
    expect.objectContaining({ access_type: "private" })
  );
  fetchMock.mockRestore();
});

it("sends a private Google Sites connector's reader groups as data access", async () => {
  const fetchMock = jest.spyOn(global, "fetch").mockResolvedValue({
    ok: true,
    json: async () => ({ id: 7, file_paths: ["site.zip"] }),
  } as Response);
  await submitGoogleSite(
    [],
    "https://example.com",
    60,
    60,
    new Date().toISOString(),
    "private",
    [1],
    "Site",
    [2, 3]
  );
  const call = fetchMock.mock.calls.find(([url]) =>
    String(url).includes("/credential/")
  );
  expect(JSON.parse(String(call?.[1]?.body))).toEqual(
    expect.objectContaining({ groups: [1], data_access: [2, 3] })
  );
  fetchMock.mockRestore();
});

it("sends manage roles as manage_access in place of groups", async () => {
  const fetchMock = jest.spyOn(global, "fetch").mockResolvedValue({
    ok: true,
    json: async () => ({ id: 7, file_paths: ["site.zip"] }),
  } as Response);
  await submitGoogleSite(
    [],
    "https://example.com",
    60,
    60,
    new Date().toISOString(),
    "private",
    [1],
    "Site",
    [2],
    [{ group_id: 1, role: "operator" }]
  );
  const call = fetchMock.mock.calls.find(([url]) =>
    String(url).includes("/credential/")
  );
  expect(JSON.parse(String(call?.[1]?.body))).toEqual(
    expect.objectContaining({
      groups: [],
      manage_access: [{ group_id: 1, role: "operator" }],
      data_access: [2],
    })
  );
  fetchMock.mockRestore();
});

it("throws a refused upload with the server's body, for the caller to show", async () => {
  const body = {
    detail: "Your team has used the playground's 2 GB of file storage.",
    policy: "playground",
  };
  const fetchMock = jest.spyOn(global, "fetch").mockResolvedValue({
    ok: false,
    status: 429,
    json: async () => body,
  } as Response);
  const upload = submitGoogleSite(
    [],
    "https://example.com",
    60,
    60,
    null,
    "public",
    []
  );
  await expect(upload).rejects.toBeInstanceOf(FetchError);
  await expect(upload).rejects.toMatchObject({ status: 429, info: body });
  fetchMock.mockRestore();
});

it("throws a refused create with the server's body, after the upload", async () => {
  const body = {
    detail: "Your team has reached the playground's limit of 5 connectors.",
    policy: "playground",
  };
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(async (url) =>
      String(url).includes("/file/upload")
        ? ({
            ok: true,
            json: async () => ({ file_paths: ["site.zip"] }),
          } as Response)
        : ({ ok: false, status: 429, json: async () => body } as Response)
    );
  const upload = submitGoogleSite(
    [],
    "https://example.com",
    60,
    60,
    null,
    "public",
    []
  );
  await expect(upload).rejects.toMatchObject({
    status: 429,
    info: body,
    message: body.detail,
  });
  fetchMock.mockRestore();
});
