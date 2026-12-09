import {
  installedIntegrations,
  integrationInstallState,
  listIntegrations,
} from "@/lib/customize/integrations";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

const expiredOrganizationSignIn = makeMemberIntegration({
  auth_mode: "shared",
  status: { state: "needs_reconnect", reason: "The token expired." },
  access: makeAccess({ state: "sign_in" }),
});

test("an integration whose organization sign-in expired stays installed and listed", () => {
  expect(integrationInstallState(expiredOrganizationSignIn)).toBe("installed");
  expect(
    installedIntegrations([expiredOrganizationSignIn], "en").map(
      (row) => row.integration.id
    )
  ).toEqual([expiredOrganizationSignIn.id]);
});

test("a Required integration whose Onyx login expired stays Required", () => {
  expect(
    integrationInstallState(
      makeMemberIntegration({
        auth_method: "onyx_login",
        status: { state: "needs_reconnect", reason: null },
        access: makeAccess({
          state: "sign_in",
          installation_policy: "REQUIRED",
        }),
      })
    )
  ).toBe("required");
});

test("an expired personal sign-in is Install, which signs in again", () => {
  expect(
    integrationInstallState(
      makeMemberIntegration({
        status: { state: "needs_reconnect", reason: null },
      })
    )
  ).toBe("install");
});

test("an integration the member turned on still shows after an admin turns it off", () => {
  const turnedOff = makeMemberIntegration({
    status: { state: "connected", reason: null },
    access: makeAccess({ state: "turned_off", user_choice: true }),
  });
  const neverChosen = makeMemberIntegration({
    id: 2,
    access: makeAccess({ state: "turned_off", user_choice: null }),
  });
  expect(listIntegrations([turnedOff, neverChosen])).toEqual([
    { integration: turnedOff, state: "unavailable" },
  ]);
});

test("a Required integration that needs the user's own sign-in stays Required and asks to sign in", () => {
  const integration = makeMemberIntegration({
    status: { state: "not_connected", reason: null },
    access: makeAccess({ state: "sign_in", installation_policy: "REQUIRED" }),
  });
  expect(integrationInstallState(integration)).toBe("requiredSignIn");
  expect(listIntegrations([integration])).toEqual([
    { integration, state: "requiredSignIn" },
  ]);
  expect(installedIntegrations([integration], "en")).toEqual([]);
});
