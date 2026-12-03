import {
  splitAtCommas,
  splitAtCommasBeforeUrls,
} from "@/lib/connectors/commaSeparatedEntries";
import { connectorConfigs } from "@/lib/connectors/connectors";
import { findConfigField } from "@/lib/connectors/utils";

describe("splitAtCommas", () => {
  it("splits and trims entries that contain commas", () => {
    expect(splitAtCommas(["a@x.com, b@x.com,", "c@x.com"])).toEqual([
      "a@x.com",
      "b@x.com",
      "c@x.com",
    ]);
  });

  it("keeps entries without a comma as entered", () => {
    expect(splitAtCommas([" a ", ""])).toEqual([" a ", ""]);
  });

  it("keeps an entry of only commas", () => {
    expect(splitAtCommas([" , "])).toEqual([" , "]);
  });
});

describe("splitAtCommasBeforeUrls", () => {
  it("keeps a comma inside a URL", () => {
    const folder = "https://a.sharepoint.com/sites/one/Shared Documents/Q1, Q2";
    expect(
      splitAtCommasBeforeUrls([
        `${folder}, https://a.sharepoint.com/sites/two,`,
      ])
    ).toEqual([folder, "https://a.sharepoint.com/sites/two"]);
  });
});

function sharepointTransform(name: string) {
  const field = findConfigField(connectorConfigs.sharepoint, name);
  return field?.type === "list" ? field.transform : undefined;
}

describe("comma-separated list fields", () => {
  it("opts in only the chosen fields", () => {
    expect(sharepointTransform("sites")).toBe(splitAtCommasBeforeUrls);
    expect(sharepointTransform("excluded_sites")).toBe(splitAtCommas);
    // Paths can contain commas.
    expect(sharepointTransform("excluded_paths")).toBeUndefined();
  });
});
