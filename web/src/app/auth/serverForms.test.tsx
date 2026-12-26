/**
 * @jest-environment jsdom
 */
import { readdirSync } from "node:fs";
import path from "node:path";
import type { ReactNode } from "react";
import { renderToString } from "react-dom/server";
import { TooltipProvider } from "@radix-ui/react-tooltip";
import { NextIntlClientProvider } from "next-intl";
import { ToastProvider } from "@opal/layouts";
import AuthLayout from "@/app/auth/layout";
import englishMessages from "@/i18n/messages/en.json";
import type { AuthTypeMetadata } from "@/lib/auth/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import SWRConfigProvider from "@/providers/SWRConfigProvider";

const mockAuthType = jest.fn<AuthTypeMetadata, []>();
const mockUser = jest.fn<object | null, []>();

// The emailed links carry a token, and the pages show their form with one.
jest.mock("next/navigation", () => ({
  ...jest.requireActual("next/navigation"),
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/auth/page",
  useSearchParams: () => new URLSearchParams("token=t"),
}));
jest.mock("next/headers", () => ({
  cookies: async () => ({
    get: () => undefined,
    getAll: () => [],
    has: () => false,
  }),
  headers: async () => new Headers(),
}));
jest.mock("next-intl/server", () => ({
  getTranslations: async (namespace: string) =>
    jest
      .requireActual<typeof import("next-intl")>("next-intl")
      .createTranslator({
        locale: "en",
        messages: jest.requireActual("@/i18n/messages/en.json"),
        namespace,
      } as never),
}));
jest.mock("@/lib/auth/svcSS", () => ({
  getAuthTypeMetadataSS: async () => mockAuthType(),
  getAuthUrlSS: async () => "/api/auth/oauth/authorize",
}));
jest.mock("@/lib/users/svcSS", () => ({
  getCurrentUserSS: async () => mockUser(),
}));
jest.mock("@/lib/app/svcSS", () => ({ fetchAppName: async () => "Onyx" }));
jest.mock("@/lib/constants", () => ({
  ...jest.requireActual<typeof import("@/lib/constants")>("@/lib/constants"),
  NEXT_PUBLIC_FORGOT_PASSWORD_ENABLED: true,
}));

const SELF_HOSTED: AuthTypeMetadata = {
  multiTenant: false,
  requiresVerification: true,
  anonymousUserEnabled: null,
  passwordMinLength: 8,
  passwordMaxLength: 64,
  passwordRequireUppercase: false,
  passwordRequireLowercase: false,
  passwordRequireDigit: false,
  passwordRequireSpecialChar: false,
  hasUsers: true,
  oauthEnabled: true,
  passwordAuthEnabled: true,
  magicLinkEnabled: true,
  emailConfigured: true,
  isPlayground: false,
  signupCodeRequired: false,
};
const DEPLOYMENTS = {
  "self-hosted": SELF_HOSTED,
  cloud: { ...SELF_HOSTED, multiTenant: true, magicLinkEnabled: false },
  playground: { ...SELF_HOSTED, multiTenant: true, isPlayground: true },
};

// Verify Email asks for the password again only when the user is known.
const VISITORS = {
  "signed out": null,
  unverified: {
    email: "ada@example.com",
    is_active: false,
    is_verified: false,
  },
};

const CASES = Object.entries(DEPLOYMENTS).flatMap(([name, deployment]) =>
  Object.entries(VISITORS).map(
    ([visitor, user]) => [`${name}, ${visitor}`, deployment, user] as const
  )
);

const PAGES = readdirSync(__dirname, { recursive: true })
  .map(String)
  .filter((file) => path.basename(file) === "page.tsx")
  .map((file) => path.dirname(file))
  .sort();

/** The server's HTML of a page below /auth, in the layout that Next gives it. */
async function serverPage(
  page: string,
  deployment: AuthTypeMetadata,
  user: object | null
): Promise<HTMLElement> {
  mockAuthType.mockReturnValue(deployment);
  mockUser.mockReturnValue(user);
  const { default: Page } = (await import(`./${page}/page`)) as {
    default: (props: object) => ReactNode | Promise<ReactNode>;
  };
  const isAsync = Page.constructor.name === "AsyncFunction";
  const content = isAsync ? (
    await Page({ searchParams: Promise.resolve({}) })
  ) : (
    <Page />
  );
  const container = document.createElement("div");
  container.innerHTML = renderToString(
    <NextIntlClientProvider
      timeZone="UTC"
      locale="en"
      messages={englishMessages}
    >
      <SWRConfigProvider
        fallback={{
          [SWR_KEYS.enterpriseSettings]: {},
          [SWR_KEYS.authType]: deployment,
        }}
      >
        <TooltipProvider>
          <ToastProvider>
            <AuthLayout>{content}</AuthLayout>
          </ToastProvider>
        </TooltipProvider>
      </SWRConfigProvider>
    </NextIntlClientProvider>
  );
  return container;
}

describe.each(CASES)("%s", (_name, deployment, user) => {
  test.each(PAGES)(
    "%s: no field takes input before React runs",
    async (page) => {
      let html: HTMLElement;
      try {
        html = await serverPage(page, deployment, user);
      } catch (error) {
        // A redirect sends no page.
        expect(String(error)).toContain("NEXT_REDIRECT");
        return;
      }
      const fields = [
        ...html.querySelectorAll("form, input, textarea, button"),
      ];
      expect(fields.filter((field) => !field.closest("[inert]"))).toEqual([]);
    }
  );
});

// Without this list, the tests above could pass on pages that render nothing.
test("the server renders the forms that the tests above look at", async () => {
  const withForm = new Set<string>();
  for (const [, deployment, user] of CASES) {
    for (const page of PAGES) {
      const html = await serverPage(page, deployment, user).catch(() => null);
      if (html?.querySelector("form")) withForm.add(page);
    }
  }
  expect([...withForm].sort()).toEqual([
    "forgot-password",
    "impersonate",
    "join",
    "login",
    "reset-password",
    "signup",
    "verify-email",
  ]);
});
