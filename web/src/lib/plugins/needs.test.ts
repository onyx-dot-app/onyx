import { needKey } from "@/lib/plugins/needs";

const unmatched = { integration_id: null, mcp_app: null };

test("two unmatched needs with one URL have different keys", () => {
  const url = "https://mcp.example.com/mcp";

  expect(needKey({ ...unmatched, url, name: "tickets" })).not.toBe(
    needKey({ ...unmatched, url, name: "issues" })
  );
});

test("the needs of one integration or one app have one key", () => {
  expect(
    needKey({ integration_id: 7, mcp_app: null, url: "a", name: "mail" })
  ).toBe(
    needKey({ integration_id: 7, mcp_app: null, url: "b", name: "files" })
  );
  expect(
    needKey({ integration_id: null, mcp_app: "google", url: "a", name: "mail" })
  ).toBe(
    needKey({
      integration_id: null,
      mcp_app: "google",
      url: "b",
      name: "files",
    })
  );
});
