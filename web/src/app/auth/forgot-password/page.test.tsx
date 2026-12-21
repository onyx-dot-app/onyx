/**
 * @jest-environment jsdom
 */
import { render, screen } from "@tests/setup/test-utils";
import ForgotPasswordPage from "@/app/auth/forgot-password/page";
import type { AuthTypeMetadata } from "@/lib/auth/types";

const mockRedirect = jest.fn();
let mockEmailConfigured = false;

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  redirect: (path: string) => mockRedirect(path),
}));

jest.mock("@/lib/constants", () => ({
  ...jest.requireActual("@/lib/constants"),
  NEXT_PUBLIC_FORGOT_PASSWORD_ENABLED: true,
}));

jest.mock("@/lib/auth/hooks", () => ({
  useAuthTypeMetadata: () => ({
    authTypeMetadata: {
      emailConfigured: mockEmailConfigured,
    } as AuthTypeMetadata,
    isLoading: false,
  }),
}));

beforeEach(() => {
  mockRedirect.mockClear();
});

test("sends the user to sign-in when no email sender is configured", () => {
  mockEmailConfigured = false;
  render(<ForgotPasswordPage />);

  expect(mockRedirect).toHaveBeenCalledWith("/auth/login");
});

test("shows the form when the backend can send email", () => {
  mockEmailConfigured = true;
  render(<ForgotPasswordPage />);

  expect(mockRedirect).not.toHaveBeenCalled();
  expect(screen.getByText("Forgot Password")).toBeInTheDocument();
});
