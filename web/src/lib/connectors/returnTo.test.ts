import { withConnectorReturn } from "@/lib/connectors/returnTo";

describe("withConnectorReturn", () => {
  test("adds the page to go back to, keeping a query the path has", () => {
    expect(withConnectorReturn("/admin/connectors/file", "/app")).toBe(
      "/admin/connectors/file?return_to=%2Fapp"
    );
    expect(
      withConnectorReturn("/admin/connectors/slack?mode=federated", "/app")
    ).toBe("/admin/connectors/slack?mode=federated&return_to=%2Fapp");
    expect(withConnectorReturn("/admin/connectors", null)).toBe(
      "/admin/connectors"
    );
  });
});
