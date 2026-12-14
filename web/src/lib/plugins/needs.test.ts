import { needKey } from "@/lib/plugins/needs";

const unmatched = { integration_id: null, catalog_key: null };

test("two unmatched needs with one URL have different keys", () => {
  const url = "https://mcp.example.com/mcp";

  expect(needKey({ ...unmatched, url, name: "tickets" })).not.toBe(
    needKey({ ...unmatched, url, name: "issues" })
  );
});

test("the needs of one integration or one catalog entry have one key", () => {
  expect(
    needKey({ integration_id: 7, catalog_key: null, url: "a", name: "mail" })
  ).toBe(
    needKey({ integration_id: 7, catalog_key: null, url: "b", name: "files" })
  );
  expect(
    needKey({
      integration_id: null,
      catalog_key: "google",
      url: "a",
      name: "mail",
    })
  ).toBe(
    needKey({
      integration_id: null,
      catalog_key: "google",
      url: "b",
      name: "files",
    })
  );
});

test("two integrations from one catalog entry have different keys", () => {
  expect(
    needKey({
      integration_id: 7,
      catalog_key: "google",
      url: "a",
      name: "mail",
    })
  ).not.toBe(
    needKey({
      integration_id: 8,
      catalog_key: "google",
      url: "a",
      name: "mail",
    })
  );
});

test("a catalog entry that no integration serves has the key catalog:<key>", () => {
  expect(
    needKey({
      integration_id: null,
      catalog_key: "google",
      url: "a",
      name: "x",
    })
  ).toBe("catalog:google");
});
