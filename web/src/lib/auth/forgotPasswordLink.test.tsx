/**
 * @jest-environment jsdom
 */
import { EmailPasswordForm } from "@/lib/auth/components";
import { render, screen, setupUser } from "@tests/setup/test-utils";

jest.mock("@/lib/auth/utils", () => ({
  ...jest.requireActual<typeof import("@/lib/auth/utils")>("@/lib/auth/utils"),
  showsForgotPassword: () => true,
}));
jest.mock("@/lib/hooks/useCaptcha", () => ({
  useCaptcha: () => ({
    getCaptchaToken: async () => undefined,
    isCaptchaEnabled: false,
  }),
}));

// Next prefetches the link, so its URL reaches the access log while the person
// still types.
test("the forgot password link does not carry the typed email", async () => {
  const user = setupUser();
  render(<EmailPasswordForm label="submit" nextUrl={null} />);

  await user.type(screen.getByTestId("email"), "ada@example.com");

  expect(
    await screen.findByRole("link", { name: "Forgot password?" })
  ).toHaveAttribute("href", "/auth/forgot-password");
});
