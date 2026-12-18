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
import { isFixtureId } from "./fixtureIds";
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
type SeedRows = Partial<SeedData> & {
  marketplaces?: MarketplaceDetail[];
  marketplaceDemo?: ReturnType<
    typeof useMarketplaceExamples
  >["marketplaceDemo"];
  workspace?: WorkspaceSeedState;
  workspaceLoading?: boolean;
  workspaceFailed?: boolean;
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

// A real list can arrive before the workspace that supplies the example.
export function pendingExample(seeds: SeedRows, id?: string | number | null) {
  if (!isFixtureId(id) || seeds.workspace) return;
  if (seeds.workspaceLoading)
    return { data: undefined, isLoading: true, error: undefined };
  if (seeds.workspaceFailed)
    return {
      data: undefined,
      isLoading: false,
      error: new Error("Could not load the demo workspace."),
    };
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

const skillExamples = skills.filter((s) => s.kind === "skill");
const pluginExamples = skills.filter((s) => s.kind === "plugin");

export function useExamples({
  id,
  canManagePlugins = false,
  workspace,
  executeDemo,
  workspaceLoading,
  workspaceFailed,
}: Pick<
  SeedRows,
  "workspace" | "executeDemo" | "workspaceLoading" | "workspaceFailed"
> & {
  id?: string;
  canManagePlugins?: boolean;
}) {
  const [now] = useState(Date.now);
  // Registered providers replace the same 17 visual fixtures until teardown.
  const { data: services } = useLocalIntegrations(
    !!workspace?.profiles.integrations
  );
  const profiles = workspace?.profiles;
  const projects = useMemo(
    () =>
      profiles?.projects ? chatExamples(now, id ?? "").projects : undefined,
    [profiles?.projects, id, now]
  );
  const { marketplaces, plugins, marketplaceDemo } = useMarketplaceExamples(
    pluginExamples,
    now,
    canManagePlugins,
    !!profiles?.plugins,
    id
  );
  return useMemo<SeedRows>(
    () => ({
      projects,
      agents: profiles?.agents ? agents : undefined,
      integrations:
        profiles?.integrations && !services?.registered
          ? integrations
          : undefined,
      automations: profiles?.automations ? workspace?.automations : undefined,
      skills: profiles?.skills ? skillExamples : undefined,
      plugins: profiles?.plugins ? plugins : undefined,
      marketplaces: profiles?.plugins ? marketplaces : undefined,
      workspace,
      workspaceLoading,
      workspaceFailed,
      executeDemo,
      marketplaceDemo,
    }),
    [
      projects,
      profiles,
      services?.registered,
      plugins,
      marketplaces,
      workspace,
      workspaceLoading,
      workspaceFailed,
      executeDemo,
      marketplaceDemo,
    ]
  );
}
