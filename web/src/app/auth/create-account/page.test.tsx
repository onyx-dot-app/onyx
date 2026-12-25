/**
 * @jest-environment jsdom
 */
import Page from "@/app/auth/create-account/page";
import { render, screen } from "@tests/setup/test-utils";

// The server renders this page, so a backend address would reach the browser.
test("the new organization button opens the sign-up page", () => {
  render(<Page />);
  expect(
    screen.getByRole("link", { name: "Create New Organization" })
  ).toHaveAttribute("href", "/auth/signup?start_new_team=true");
});
