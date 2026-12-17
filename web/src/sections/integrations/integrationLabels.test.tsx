import { renderHook } from "@tests/setup/test-utils";
import {
  INTEGRATION_STATE_REASONS,
  type IntegrationStateReason,
} from "@/lib/integrations/types";
import type { AdminIntegration } from "@/lib/integrations/types";
import {
  useIntegrationLabels,
  useIntegrationStateCopy,
} from "@/sections/integrations/integrationLabels";

function stateCopy() {
  return renderHook(() => useIntegrationStateCopy()).result.current;
}

// The reasons that tell the user what to do or what happened. Never
// connected and turned off need no line: Connect says it all.
const MEMBER_REASONS: [IntegrationStateReason, string][] = [
  ["not_set_up", "Ask your admin to set this up."],
  ["no_access", "Ask your admin for access."],
  ["organization_not_connected", "Ask your admin to fix this."],
  ["sign_in_expired", "Your sign-in expired."],
  ["sign_in_revoked", "Your sign-in was revoked."],
  ["sign_in_settings_changed", "The sign-in settings changed."],
  ["needs_more_access", "Connect again to give more access."],
  [
    "onyx_login_unavailable",
    "This integration uses your single sign-on. Sign out of Onyx and sign in again with SSO to use it.",
  ],
];

describe("useIntegrationStateCopy", () => {
  it.each(MEMBER_REASONS)(
    "gives one sentence for the %s reason",
    (reason, text) => {
      expect(
        stateCopy().memberReason({
          state: "not_connected",
          reason,
          message: "The service text.",
        })
      ).toBe(text);
    }
  );

  it("shows only an Onyx login that does not work in the error color", () => {
    const copy = stateCopy();
    expect(copy.memberReasonColor("onyx_login_unavailable")).toBe(
      "status-error-05"
    );
    for (const reason of ["sign_in_expired", "no_access", null] as const)
      expect(copy.memberReasonColor(reason)).toBe("text-03");
  });

  it("gives no line to a member who never connected or turned it off", () => {
    const copy = stateCopy();
    for (const reason of ["never_connected", "turned_off"] as const)
      expect(
        copy.memberReason({ state: "not_connected", reason, message: null })
      ).toBeNull();
  });

  it("asks the admin for setup when Not available has no known reason", () => {
    expect(
      stateCopy().memberReason({
        state: "not_available",
        reason: null,
        message: null,
      })
    ).toBe("Ask your admin to set this up.");
  });

  it("shows the service's words for a code the client does not know", () => {
    const access = {
      state: "not_connected" as const,
      // A code that a newer server sends.
      reason: "vendor_paused" as IntegrationStateReason,
      message: "The vendor paused the app.",
    };
    expect(stateCopy().memberReason(access)).toBe("The vendor paused the app.");
  });

  it("gives a connected integration no reason", () => {
    expect(
      stateCopy().memberReason({
        state: "connected",
        reason: "sign_in_expired",
        message: null,
      })
    ).toBeNull();
  });

  it("gives an admin the setup step only while setup is needed", () => {
    const copy = stateCopy();
    expect(
      copy.adminReason({ setup_reason: "missing_client", message: null })
    ).toBe("Add the OAuth client ID and secret.");
    expect(
      copy.adminReason({ setup_reason: "not_set_up", message: null })
    ).toBe("Finish the setup.");
    expect(copy.adminReason({ setup_reason: null, message: null })).toBeNull();
  });

  it("tells an admin to reconnect an organization account that the service refused", () => {
    const copy = stateCopy();
    const refused = {
      setup_reason: "organization_not_connected" as const,
      message: "The service refused the sign-in. Connect it again.",
      organization_status: {
        state: "needs_reconnect" as const,
        reason: "The service refused the sign-in. Connect it again.",
        uses_organization_connection: true,
      },
    };
    expect(copy.adminSetupState(refused)).toBe("needs_reconnect");
    expect(copy.adminLabel(copy.adminSetupState(refused))).toBe(
      "Needs reconnect"
    );
    expect(copy.adminReason({ ...refused, auth_method: "api_key" })).toBe(
      "The service refused the key. Connect it again."
    );
    expect(copy.adminReason({ ...refused, auth_method: "oauth2" })).toBe(
      "The service refused the sign-in. Connect it again."
    );
    expect(
      copy.adminSetupState({
        organization_status: {
          ...refused.organization_status,
          state: "not_set_up",
        },
      })
    ).toBe("needs_setup");
  });

  it("shows the service's words only where the copy is generic", () => {
    const copy = stateCopy();
    expect(
      copy.serviceMessage({
        reason: "sign_in_revoked",
        message: "invalid_client",
      })
    ).toBe("invalid_client");
    expect(
      copy.serviceMessage({
        reason: "sign_in_expired",
        message: "token expired",
      })
    ).toBeNull();
  });

  it("says why a product of an app is off", () => {
    const copy = stateCopy();
    expect(copy.productReason("needs_own_client")).toBe(
      "Needs your own OAuth app."
    );
    expect(copy.productReason(null)).toBeNull();
  });

  it("names every state with the same words in each view", () => {
    const copy = stateCopy();
    expect(
      (["not_available", "not_connected", "connected"] as const).map(
        copy.memberLabel
      )
    ).toEqual(["Not available", "Not connected", "Connected"]);
    expect(
      (["needs_setup", "off", "available", "required"] as const).map(
        copy.adminLabel
      )
    ).toEqual(["Needs setup", "Restricted", "Available", "Required"]);
  });

  it("has copy or a deliberate blank for every reason code", () => {
    const copy = stateCopy();
    const blank = INTEGRATION_STATE_REASONS.filter(
      (reason) =>
        copy.memberReason({ state: "not_connected", reason, message: null }) ===
          null &&
        copy.adminReason({ setup_reason: reason, message: null }) ===
          "Finish the setup." &&
        reason !== "not_set_up"
    );
    expect(blank).toEqual(["turned_off", "never_connected"]);
  });
});

describe("useIntegrationLabels", () => {
  it.each([
    ["none", null, "No sign-in"],
    ["shared", "api_key", "API key · one key for everyone"],
    ["individual", "api_key", "API key · each user adds their own"],
    ["individual", "oauth2", "OAuth · each user signs in"],
    ["shared", "oauth2", "OAuth · one account for the organization"],
    ["shared", "client_credentials", "OAuth · machine to machine"],
    ["individual", "onyx_login", "Pass-through (Onyx login)"],
  ] as const)(
    "names a %s %s sign-in by its intent",
    (authMode, authMethod, label) => {
      const labels = renderHook(() => useIntegrationLabels()).result.current;
      const integration: Pick<AdminIntegration, "auth_mode" | "auth_method"> = {
        auth_mode: authMode,
        auth_method: authMethod,
      };
      expect(labels.signIn(integration)).toBe(label);
    }
  );
});
