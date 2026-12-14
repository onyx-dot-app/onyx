import {
  keptMarketplaceFilter,
  marketplaceFilterGroups,
  matchesMarketplaceFilter,
  ownerFilterValue,
  type MarketplaceFilterOption,
} from "@/lib/customize/sources";

const COPY = {
  organization: { title: "From your organization", all: "All of ours" },
  onyx: { title: "From Onyx" },
};
const library: MarketplaceFilterOption = {
  value: "library",
  title: "Organization library",
  owner: "organization",
};
const upload: MarketplaceFilterOption = {
  value: "upload",
  title: "Made by members",
  owner: "organization",
};
const builtIn: MarketplaceFilterOption = {
  value: "builtin",
  title: "Onyx library",
  owner: "onyx",
};

function values(options: MarketplaceFilterOption[]) {
  return marketplaceFilterGroups(options, COPY).map((group) => [
    group.title,
    group.options.map((option) => option.value),
  ]);
}

test("an owner's row that keeps all its marketplaces shows only beside another owner", () => {
  expect(values([library, upload])).toEqual([
    ["From your organization", ["library", "upload"]],
  ]);
  expect(values([library, upload, builtIn])).toEqual([
    ["From your organization", ["owner:organization", "library", "upload"]],
    ["From Onyx", ["builtin"]],
  ]);
  expect(values([])).toEqual([]);
});

test("a row passes its own marketplace, its owner's row and no filter", () => {
  expect(matchesMarketplaceFilter(library, null)).toBe(true);
  expect(matchesMarketplaceFilter(library, "library")).toBe(true);
  expect(matchesMarketplaceFilter(library, "upload")).toBe(false);
  expect(
    matchesMarketplaceFilter(library, ownerFilterValue("organization"))
  ).toBe(true);
  expect(
    matchesMarketplaceFilter(builtIn, ownerFilterValue("organization"))
  ).toBe(false);
});

test("an owner's row that is gone gives way to the owner's one marketplace", () => {
  const kept = (value: string | null, options: MarketplaceFilterOption[]) =>
    keptMarketplaceFilter(
      value,
      options,
      marketplaceFilterGroups(options, COPY)
    );
  const organization = ownerFilterValue("organization");
  expect(kept(organization, [library, upload, builtIn])).toBe(organization);
  // The last upload is gone, so the built-ins must not come back.
  expect(kept(organization, [library, builtIn])).toBe("library");
  expect(kept(organization, [builtIn])).toBeNull();
  expect(kept("upload", [library, builtIn])).toBeNull();
  expect(kept(null, [library, builtIn])).toBeNull();
});
