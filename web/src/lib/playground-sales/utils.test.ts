import {
  ASK_ADMIN_HANDOFF,
  NO_HANDOFF,
  panelHandoff,
} from "@tests/setup/salesHandoffTestUtils";
import { FetchError } from "@/lib/fetcher";
import {
  playgroundRefusalDetail,
  salesHandoffParts,
  withSalesTail,
} from "@/lib/playground-sales/utils";

const admin = panelHandoff(jest.fn());
const member = ASK_ADMIN_HANDOFF;
const none = NO_HANDOFF;

describe("the sentence a surface shows", () => {
  test("a tooltip ends with the way to sales for everyone it has one for", () => {
    expect(withSalesTail("Limit reached.", admin)).toBe(
      "Limit reached. Talk to sales."
    );
    expect(withSalesTail("Limit reached.", member)).toBe(
      "Limit reached. Contact your admin."
    );
    expect(withSalesTail("Limit reached.", none)).toBe("Limit reached.");
  });

  test("a surface with a control gives an admin the control, not the sentence", () => {
    expect(salesHandoffParts("Limit reached.", admin)).toEqual({
      text: "Limit reached.",
      action: admin.kind === "panel" ? admin.action : null,
    });
    expect(salesHandoffParts("Limit reached.", member)).toEqual({
      text: "Limit reached. Contact your admin.",
      action: null,
    });
    expect(salesHandoffParts("Limit reached.", none)).toEqual({
      text: "Limit reached.",
      action: null,
    });
  });
});

describe("playground refusals", () => {
  const limitBody = {
    detail: "Your team has reached the playground's limit of 5 connectors.",
    error_code: "RATE_LIMITED",
    policy: "playground",
  };

  test("a playground limit", () => {
    expect(playgroundRefusalDetail(new FetchError("x", 429, limitBody))).toBe(
      limitBody.detail
    );
  });

  test("a change refused in the read-only week", () => {
    const body = {
      detail: "The trial has ended, so the playground is read-only.",
      error_code: "TRIAL_READ_ONLY",
      policy: "playground",
    };
    expect(playgroundRefusalDetail(new FetchError("x", 403, body))).toBe(
      body.detail
    );
  });

  test("a feature the playground does not offer", () => {
    const body = {
      detail: "This model is not available on the playground.",
      error_code: "PLAYGROUND_RESTRICTED",
    };
    expect(playgroundRefusalDetail(new FetchError("x", 403, body))).toBe(
      body.detail
    );
  });

  test("any other error is not one", () => {
    expect(
      playgroundRefusalDetail(
        new FetchError("x", 429, {
          detail: "Slow down.",
          policy: "cloud_trial",
        })
      )
    ).toBeNull();
    expect(playgroundRefusalDetail(new FetchError("x", 500, null))).toBeNull();
    expect(playgroundRefusalDetail(new Error("network"))).toBeNull();
    expect(playgroundRefusalDetail(undefined)).toBeNull();
    expect(playgroundRefusalDetail(limitBody)).toBeNull();
    expect(
      playgroundRefusalDetail(
        new FetchError("x", 429, { detail: "", policy: "playground" })
      )
    ).toBeNull();
  });
});
