import Page from "@/app/ee/agents/stats/[id]/page";

const mockRedirect = jest.fn();
const mockNotFound = jest.fn();
jest.mock("@opal/navigation", () => ({
  redirect: (path: string) => mockRedirect(path),
  notFound: () => mockNotFound(),
}));

afterEach(() => {
  mockRedirect.mockReset();
  mockNotFound.mockReset();
});

test("the old stats URL opens the Activity tab of the agent's page", async () => {
  await Page({ params: Promise.resolve({ id: "7" }) });
  expect(mockRedirect).toHaveBeenCalledWith(
    "/app/customize/agents/7?tab=activity"
  );
});

test("an id that is not a number is not found", async () => {
  mockNotFound.mockImplementation(() => {
    throw new Error("NEXT_NOT_FOUND");
  });
  await expect(
    Page({ params: Promise.resolve({ id: "abc" }) })
  ).rejects.toThrow("NEXT_NOT_FOUND");
  expect(mockRedirect).not.toHaveBeenCalled();
});
