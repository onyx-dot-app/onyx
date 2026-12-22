import { buildAgentAvatarUrl } from "@/lib/agents/utils";

test("a new avatar image gets a new URL, so a cached image does not stay", () => {
  expect(buildAgentAvatarUrl(7, "file-a")).not.toBe(
    buildAgentAvatarUrl(7, "file-b")
  );
  expect(buildAgentAvatarUrl(7, "file-a")).toBe(
    "/api/persona/7/avatar?v=file-a"
  );
});
