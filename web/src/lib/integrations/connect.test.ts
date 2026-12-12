import {
  connectWithOAuth,
  connectStep,
  RedirectRefusedError,
} from "@/lib/integrations/connect";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  loadPage: jest.fn(),
}));
jest.mock("@/lib/oauth/launch", () => ({
  ...jest.requireActual("@/lib/oauth/launch"),
  launchOAuth: jest.fn(),
}));

test.each([
  {
    auth_method: "oauth2",
    auth_mode: "individual",
    state: "not_connected",
    step: "sign_in",
  },
  {
    auth_method: "api_key",
    auth_mode: "individual",
    state: "needs_reconnect",
    step: "sign_in",
  },
  {
    auth_method: "oauth2",
    auth_mode: "individual",
    state: "connected",
    step: "turn_on",
  },
  {
    auth_method: "oauth2",
    auth_mode: "shared",
    state: "not_connected",
    step: "turn_on",
  },
  {
    auth_method: "onyx_login",
    auth_mode: "individual",
    state: "connected",
    step: "turn_on",
  },
  {
    auth_method: "onyx_login",
    auth_mode: "individual",
    state: "not_connected",
    step: null,
  },
  {
    auth_method: "onyx_login",
    auth_mode: "individual",
    state: "needs_reconnect",
    step: null,
  },
] as const)(
  "Connect of a $auth_mode $auth_method integration that is $state: $step",
  ({ auth_method, auth_mode, state, step }) => {
    expect(
      connectStep(
        makeMemberIntegration({
          auth_method,
          auth_mode,
          status: { state, reason: null, uses_organization_connection: false },
        })
      )
    ).toBe(step);
  }
);

test("a blocked tab moves the sign-in to this page if it kept its state", async () => {
  const { launchOAuth, OAuthLaunchError } =
    jest.requireMock<typeof import("@/lib/oauth/launch")>("@/lib/oauth/launch");
  const { loadPage } =
    jest.requireMock<typeof import("@opal/navigation")>("@opal/navigation");
  jest
    .mocked(launchOAuth)
    .mockRejectedValue(new OAuthLaunchError("popup_blocked"));
  const start = jest.fn().mockResolvedValue("https://provider/auth");

  await expect(connectWithOAuth(start, "/back", () => true)).resolves.toBe(
    "redirected"
  );
  expect(loadPage).toHaveBeenCalledWith("https://provider/auth");

  jest.mocked(loadPage).mockClear();
  await expect(
    connectWithOAuth(start, "/back", () => false)
  ).rejects.toBeInstanceOf(RedirectRefusedError);
  expect(loadPage).not.toHaveBeenCalled();

  // A sign-in that fails to start leaves the page as it was.
  const beforeRedirect = jest.fn(() => true);
  await expect(
    connectWithOAuth(
      () => Promise.reject(new Error("start failed")),
      "/back",
      beforeRedirect
    )
  ).rejects.toThrow("start failed");
  expect(beforeRedirect).not.toHaveBeenCalled();
});
