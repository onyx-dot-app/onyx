import { agents, integrations, skills } from "./catalogExamples";
import { useMarketplaceExamples } from "@/lib/marketplaces/useMarketplaceExamples";
import type { WorkspaceCommand } from "./workspace";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  DemoAutomation,
  LocalServices,
  WorkspaceSeedState,
} from "@onyx-ai/shared/api";
import type { MarketplaceDetail } from "@/lib/marketplaces/types";
import { chatExamples } from "./chatExamples";
import { createContext, useContext, useMemo, useState } from "react";
import type { Agent } from "@/lib/agents/types";
import type { Project } from "@/lib/projects/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { Skill } from "@/lib/skills/types";

interface SeedData {
  projects: Project[];
  agents: Agent[];
  automations: DemoAutomation[];
  skills: Skill[];
  integrations: MemberIntegration[];
  plugins: Skill[];
}

export type Collection = keyof SeedData;
const localCollections: Collection[] = [
  "projects",
  "agents",
  "automations",
  "skills",
  "integrations",
  "plugins",
];
type SeedRows = Partial<SeedData> & {
  marketplaces?: MarketplaceDetail[];
  marketplaceDemo?: ReturnType<
    typeof useMarketplaceExamples
  >["marketplaceDemo"];
  workspace?: WorkspaceSeedState;
  workspaceLoading?: boolean;
  executeDemo?: (change: WorkspaceCommand) => Promise<void>;
};
export const SeedContext = createContext<SeedRows>({});
export function useSeedRows<T>(
  data: T[] | undefined,
  examples: T[] | undefined
) {
  return useMemo(
    () => (examples ? [...examples, ...(data ?? [])] : data),
    [data, examples]
  );
}
export function useSeeds() {
  return useContext(SeedContext);
}

export function useLocalIntegrations(enabled = true) {
  return useSWR<LocalServices>(
    enabled ? SWR_KEYS.devIntegrations : null,
    errorHandlingFetcher,
    {
      shouldRetryOnError: false,
    }
  );
}

export function useExamples(
  id: string | undefined,
  canManagePlugins = false,
  workspace?: WorkspaceSeedState,
  executeDemo?: SeedRows["executeDemo"],
  workspaceLoading = false
) {
  const [local, setEnabled] = useState<Collection[]>([]);
  const [now] = useState(Date.now);
  // Registered providers replace the same 17 visual fixtures until teardown.
  const { data: services } = useLocalIntegrations(
    !!workspace?.profiles.integrations
  );
  const registered = services?.registered;
  const enabled = useMemo(
    () =>
      workspace
        ? localCollections.filter(
            (key) =>
              workspace.profiles[key] && !(key === "integrations" && registered)
          )
        : local,
    [workspace, local, registered]
  );
  const catalog = useMemo(() => {
    const { projects } = chatExamples(now, id ?? "");
    return {
      projects,
      agents,
      skills: skills.filter((s) => s.kind === "skill"),
      plugins: skills.filter((s) => s.kind === "plugin"),
      integrations,
    };
  }, [id, now]);
  const { marketplaces, plugins, marketplaceDemo } = useMarketplaceExamples(
    catalog.plugins,
    now,
    canManagePlugins,
    enabled.includes("plugins"),
    id
  );
  const data = useMemo(
    () => ({
      ...catalog,
      plugins,
      automations: workspace?.automations ?? [],
    }),
    [catalog, plugins, workspace?.automations]
  );
  const rows = useMemo<SeedRows>(
    () => ({
      ...Object.fromEntries(enabled.map((key) => [key, data[key]])),
      workspace,
      workspaceLoading,
      executeDemo,
      marketplaceDemo,
      marketplaces: enabled.includes("plugins") ? marketplaces : undefined,
    }),
    [
      enabled,
      data,
      marketplaces,
      marketplaceDemo,
      workspace,
      workspaceLoading,
      executeDemo,
    ]
  );
  return { data, enabled, setEnabled, rows, marketplaces };
}
