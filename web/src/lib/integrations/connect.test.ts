import {
  connectAction,
  connectWithOAuth,
  RedirectRefusedError,
} from "@/lib/integrations/connect";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  loadPage: jest.fn(),
}));
jest.mock("@/lib/oauth/launch", () => ({
  ...jest.requireActual("@/lib/oauth/launch"),
  launchOAuth: jest.fn(),
}));

test("a member reconnects an own connection but not the organization one", () => {
  const needsReconnect = {
    state: "needs_reconnect" as const,
    reason: "Expired",
  };
  expect(
    connectAction(
      makeMemberIntegration({ auth_mode: "individual", status: needsReconnect })
    )
  ).toBe("reconnect");
  expect(
    connectAction(
      makeMemberIntegration({ auth_mode: "shared", status: needsReconnect })
    )
  ).toBeNull();
});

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
