import {
  CUSTOMIZE_TABS,
  customizeTabHref,
  pluginsHref,
} from "@/lib/customize/paths";
import type { Collection } from "@/lib/dev/hooks";

export function pageCollections(
  path: string,
  agent: boolean
): (Collection | "chats")[] {
  if (path.startsWith("/app/automations")) return ["automations"];
  // /app/agents redirects to Customize, so only an agent page lists agents
  // first here.
  if (agent) return ["agents"];
  if (
    path === pluginsHref("admin") ||
    path.startsWith(pluginsHref("admin") + "/")
  )
    return ["plugins"];
  if (path.startsWith("/app/customize")) {
    const sections: (Collection | "chats")[] = [...CUSTOMIZE_TABS];
    return sections.sort(
      (a, b) => Number(path.includes("/" + b)) - Number(path.includes("/" + a))
    );
  }
  if (path === "/app") return ["chats", "projects"];
  return [];
}

export function listAfterClear(path: string) {
  const tab = CUSTOMIZE_TABS.find((key) =>
    path.startsWith(customizeTabHref(key) + "/")
  );
  if (tab) return customizeTabHref(tab);
  if (path.startsWith(pluginsHref("admin") + "/")) return pluginsHref("admin");
  return path.startsWith("/app/automations") ? "/app/automations" : "/app";
}
