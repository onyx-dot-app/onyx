import Page from "@/app/app/customize/(personal)/skills/(list)/installed/page";

const mockRedirect = jest.fn();
jest.mock("@opal/navigation", () => ({
  redirect: (path: string) => mockRedirect(path),
}));

test("the installed path opens the Your skills page", () => {
  Page();
  expect(mockRedirect).toHaveBeenCalledWith(
    "/app/customize/skills?section=yours"
  );
});
