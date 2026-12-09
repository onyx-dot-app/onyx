import { connectAction, needsAdmin } from "@/lib/integrations/connect";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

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

test("an integration that an admin turned off asks for nothing", () => {
  const turnedOff = makeMemberIntegration({
    access: makeAccess({ state: "turned_off" }),
  });
  expect(connectAction(turnedOff)).toBeNull();
  expect(needsAdmin(turnedOff)).toBe(false);
});
