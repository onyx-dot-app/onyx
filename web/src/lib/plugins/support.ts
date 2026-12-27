import type { PluginDetail, PluginUnusedPart } from "@/lib/plugins/types";

/** The parts of a plugin that Onyx does not run: the plugin.json parts it
 * skips, its local (stdio) MCP servers, its remote MCP servers without a usable
 * URL or transport and the hook entries it skips. */
export interface PluginUnsupported {
  parts: PluginUnusedPart[];
  localServers: number;
  remoteServers: number;
  skippedHooks: number;
}

export function pluginUnsupported(plugin: PluginDetail): PluginUnsupported {
  return {
    parts: plugin.manifest?.unused_parts ?? [],
    localServers: plugin.needs.filter((need) => need.transport === "stdio")
      .length,
    remoteServers: plugin.needs.filter(
      (need) => !need.supported && need.transport !== "stdio"
    ).length,
    skippedHooks: plugin.hooks.filter((hook) => !hook.supported).length,
  };
}

/** Whether only part of a plugin works in Onyx. */
export function isPartlySupported(plugin: PluginDetail | null): boolean {
  if (plugin === null) return false;
  const unsupported = pluginUnsupported(plugin);
  return (
    unsupported.parts.length > 0 ||
    unsupported.localServers > 0 ||
    unsupported.remoteServers > 0 ||
    unsupported.skippedHooks > 0
  );
}
