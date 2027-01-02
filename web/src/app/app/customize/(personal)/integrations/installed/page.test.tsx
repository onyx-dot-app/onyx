import Page from "@/app/app/customize/(personal)/integrations/installed/page";

const mockRedirect = jest.fn();
jest.mock("@opal/navigation", () => ({
  redirect: (path: string) => mockRedirect(path),
}));

test("the installed path opens the Your integrations page", () => {
  Page();
  expect(mockRedirect).toHaveBeenCalledWith(
    "/app/customize/integrations?section=yours"
  );
});
