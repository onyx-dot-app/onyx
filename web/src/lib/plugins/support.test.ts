import { isPartlySupported, pluginUnsupported } from "@/lib/plugins/support";
import type { PluginNeedView } from "@onyx-ai/shared/api";
import type { PluginDetail, PluginHook } from "@/lib/plugins/types";

function hook(supported: boolean): PluginHook {
  return {
    event: supported ? "PreToolUse" : "Notification",
    matcher: null,
    type: "command",
    command: "x",
    arguments: null,
    timeout_seconds: null,
    block_on_failure: false,
    unsupported_reason: supported ? null : "Onyx does not run it.",
    supported,
  };
}

function need(transport: string): PluginNeedView {
  return {
    kind: "mcp",
    name: "server",
    url: transport === "stdio" ? null : "https://mcp.example.com",
    transport,
    url_problem: null,
    supported: transport !== "stdio",
    state: transport === "stdio" ? "not_available" : "connected",
    reason: transport === "stdio" ? "not_supported" : null,
    integration_id: null,
    catalog_key: null,
    can_set_up: false,
    can_set_up_personally: false,
  };
}

function plugin(over: Partial<PluginDetail> = {}): PluginDetail {
  return { manifest: null, skills: [], needs: [], hooks: [], ...over };
}

test("a plugin whose parts all run is fully supported", () => {
  expect(
    isPartlySupported(plugin({ needs: [need("http")], hooks: [hook(true)] }))
  ).toBe(false);
  expect(isPartlySupported(null)).toBe(false);
});

test("a local server, a skipped hook or an unused part makes it partly supported", () => {
  expect(isPartlySupported(plugin({ needs: [need("stdio")] }))).toBe(true);
  expect(isPartlySupported(plugin({ hooks: [hook(false)] }))).toBe(true);
  expect(
    pluginUnsupported(
      plugin({
        manifest: {
          name: "kit",
          version: null,
          description: null,
          author: null,
          homepage: null,
          repository: null,
          license: null,
          keywords: [],
          unused_parts: ["agents"],
        },
        needs: [need("stdio"), need("http")],
        hooks: [hook(false), hook(true)],
      })
    )
  ).toEqual({
    parts: ["agents"],
    localServers: 1,
    remoteServers: 0,
    skippedHooks: 1,
  });
});

test("a remote server without a usable URL makes it partly supported", () => {
  const remote: PluginNeedView = {
    ...need("http"),
    url: null,
    url_problem: "variable",
    supported: false,
    state: "not_available",
    reason: "not_supported",
  };
  expect(isPartlySupported(plugin({ needs: [remote] }))).toBe(true);
  expect(pluginUnsupported(plugin({ needs: [remote, need("stdio")] }))).toEqual(
    { parts: [], localServers: 1, remoteServers: 1, skippedHooks: 0 }
  );
});
