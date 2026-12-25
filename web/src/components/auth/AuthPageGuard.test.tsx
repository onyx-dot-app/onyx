/**
 * @jest-environment jsdom
 */
import { hydrateRoot } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { TooltipProvider } from "@radix-ui/react-tooltip";
import { NextIntlClientProvider } from "next-intl";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import AuthPageGuard from "@/components/auth/AuthPageGuard";
import { EmailPasswordForm } from "@/lib/auth/components";
import englishMessages from "@/i18n/messages/en.json";
import { SWR_KEYS } from "@/lib/swr-keys";
import SWRConfigProvider from "@/providers/SWRConfigProvider";
import { act, screen, waitFor } from "@tests/setup/test-utils";

jest.mock("next/navigation", () => ({
  ...jest.requireActual("next/navigation"),
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/auth/login",
}));
jest.mock("@/lib/hooks/useCaptcha", () => ({
  useCaptcha: () => ({
    getCaptchaToken: async () => undefined,
    isCaptchaEnabled: false,
  }),
}));

// Each side parses its own copy of the settings response.
function loginPage() {
  const enterpriseSettings: unknown = JSON.parse('{"use_custom_logo":true}');
  return (
    <NextIntlClientProvider
      timeZone="UTC"
      locale="en"
      messages={englishMessages}
    >
      <SWRConfigProvider
        fallback={{ [SWR_KEYS.enterpriseSettings]: enterpriseSettings }}
      >
        <TooltipProvider>
          <AuthPageGuard>
            <AuthFlowContainer>
              <EmailPasswordForm label="submit" nextUrl={null} />
            </AuthFlowContainer>
          </AuthPageGuard>
        </TooltipProvider>
      </SWRConfigProvider>
    </NextIntlClientProvider>
  );
}

afterEach(() => document.body.replaceChildren());

function serverPage(): HTMLElement {
  const container = document.createElement("div");
  document.body.append(container);
  container.innerHTML = renderToString(loginPage());
  return container;
}

test("a custom logo hydrates without a mismatch", async () => {
  const now = jest.spyOn(Date, "now").mockReturnValue(1);
  const container = serverPage();
  now.mockRestore();
  const serverLogo = container.querySelector("img")?.getAttribute("src");
  expect(serverLogo).toBe("/api/enterprise-settings/logo?v=1");
  const onRecoverableError = jest.fn();

  await act(async () => {
    hydrateRoot(container, loginPage(), { onRecoverableError });
  });

  // An attribute mismatch writes to console.error, which fails the test.
  expect(onRecoverableError).not.toHaveBeenCalled();
  expect(screen.getByRole("img")).toHaveAttribute("src", serverLogo);
});

test("the server's page takes no input until React runs", async () => {
  const container = serverPage();
  const page = container.querySelector("[inert]");
  expect(page).toContainElement(container.querySelector("input"));

  await act(async () => {
    hydrateRoot(container, loginPage());
  });

  expect(page).toBeInTheDocument();
  expect(page).not.toHaveAttribute("inert");
});

test("a saved login that the browser fills before hydration can sign in", async () => {
  const container = serverPage();
  for (const field of container.querySelectorAll("input")) {
    field.value = field.name === "email" ? "ada@example.com" : "hunter2hunter2";
  }

  await act(async () => {
    hydrateRoot(container, loginPage());
  });

  expect(screen.getByTestId("email")).toHaveValue("ada@example.com");
  expect(screen.getByTestId("password")).toHaveValue("hunter2hunter2");
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Sign In" })).toBeEnabled()
  );
});
