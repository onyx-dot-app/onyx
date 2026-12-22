import {
  ownClientRequired,
  parsePositiveId,
  productAllowed,
} from "@/lib/integrations/utils";

describe("route ID boundary", () => {
  test.each(["7", "0007", String(Number.MAX_SAFE_INTEGER)])(
    "accepts positive safe integer %s",
    (value) => {
      expect(parsePositiveId(value)).toBe(Number(value));
    }
  );

  test.each([
    undefined,
    "",
    "0",
    "-7",
    "7.1",
    "7abc",
    "1e2",
    "0x7",
    "Infinity",
    "NaN",
    " 7",
    "9007199254740992",
  ])("rejects an invalid ID %s", (value) => {
    expect(parsePositiveId(value)).toBeNull();
  });
});

describe("catalog client rules", () => {
  const ENTRY = { needs_oauth_client: true, onyx_client_available: true };

  test("only an entry with no Onyx client requires the own client", () => {
    expect(ownClientRequired(ENTRY)).toBe(false);
    expect(ownClientRequired({ ...ENTRY, onyx_client_available: false })).toBe(
      true
    );
  });

  test("the own client serves every product", () => {
    expect(productAllowed({ allowed: false }, true)).toBe(true);
    expect(productAllowed({ allowed: false }, false)).toBe(false);
    expect(productAllowed({ allowed: true }, false)).toBe(true);
  });
});
