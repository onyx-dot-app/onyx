/**
 * @jest-environment jsdom
 */
import Cookies from "js-cookie";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { ValidSources } from "@/lib/connectors/types/source";
import { GoogleOAuthSetup } from "@/views/admin/connectors/AddConnectorPage/form/google/GoogleOAuthSetup";

// The tab renders Opal markdown. Under Jest, react-markdown's default export
// loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

const mockLoad = jest.fn();
let mockParams = new URLSearchParams();
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useSearchParams: () => mockParams,
}));
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({ load: mockLoad }),
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({ isGlobalHolder: true }),
}));

const mockHandOffSignIn = jest.fn((_url: string) => false);
jest.mock("@/lib/oauth/launch", () => ({
  handOffSignIn: (url: string) => mockHandOffSignIn(url),
}));

const AUTH_URL = "https://accounts.google.com/o/oauth2/auth?client_id=c";
const APP_JSON = JSON.stringify({
  web: { client_id: "c", client_secret: "s" },
});

afterEach(() => {
  jest.restoreAllMocks();
  mockLoad.mockClear();
  mockHandOffSignIn.mockClear();
  Cookies.remove("connector_return_to_google-drive", { path: "/" });
});

async function signIn(
  source:
    | ValidSources.GoogleDrive
    | ValidSources.Gmail = ValidSources.GoogleDrive
): Promise<void> {
  const route = source === ValidSources.Gmail ? "gmail" : "google-drive";
  mockFetch({
    "POST /api/manage/credential": { id: 3 },
    [`/api/manage/connector/${route}/authorize/3`]: { auth_url: AUTH_URL },
  });
  const user = setupUser();
  const { container } = render(<GoogleOAuthSetup source={source} />);
  const picker =
    container.querySelector<HTMLInputElement>('input[type="file"]');
  if (!picker) throw new Error("No file input");
  await user.upload(
    picker,
    new File([APP_JSON], "app.json", { type: "application/json" })
  );
  const authButton = screen.getByRole("button", {
    name: `Authenticate with ${source === ValidSources.Gmail ? "Gmail" : "Google Drive"}`,
  });
  await waitFor(() => expect(authButton).toBeEnabled());
  await user.click(authButton);
  await waitFor(() => expect(mockHandOffSignIn).toHaveBeenCalledWith(AUTH_URL));
}

test("can start again when the desktop app opened the browser", async () => {
  mockHandOffSignIn.mockReturnValueOnce(true);

  await signIn();

  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Authenticate with Google Drive" })
    ).toBeEnabled()
  );
  expect(mockLoad).not.toHaveBeenCalled();
});

test("keeps the page to go back to across the Google sign-in", async () => {
  mockParams = new URLSearchParams({ return_to: "/app" });

  await signIn();

  await waitFor(() => expect(mockLoad).toHaveBeenCalledWith(AUTH_URL));
  expect(Cookies.get("connector_return_to_google-drive")).toBe("/app");
});

test("a sign-in with no page to go back to clears an old one", async () => {
  mockParams = new URLSearchParams();
  Cookies.set("connector_return_to_google-drive", "/app", { path: "/" });

  await signIn();

  await waitFor(() => expect(mockLoad).toHaveBeenCalledWith(AUTH_URL));
  expect(Cookies.get("connector_return_to_google-drive")).toBeUndefined();
});

test("a Gmail sign-in leaves the Google Drive sign-in's page alone", async () => {
  mockParams = new URLSearchParams();
  Cookies.set("connector_return_to_google-drive", "/app", { path: "/" });

  await signIn(ValidSources.Gmail);

  await waitFor(() => expect(mockLoad).toHaveBeenCalledWith(AUTH_URL));
  expect(Cookies.get("connector_return_to_google-drive")).toBe("/app");
});
