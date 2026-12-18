import { agents, integrations, automations, skills } from "./catalogExamples";
import { useMarketplaceExamples } from "@/lib/marketplaces/useMarketplaceExamples";
import type { WorkspaceCommand } from "./workspace";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { LocalServices, WorkspaceSeedState } from "@onyx-ai/shared/api";
import type { MarketplaceDetail } from "@/lib/marketplaces/types";
import { chatExamples } from "./chatExamples";
import { createContext, useContext, useEffect, useMemo, useState } from "react";
import type { Agent } from "@/lib/agents/types";
import type { Project } from "@/lib/projects/types";
import { recordedCatalog } from "./catalogSimulation";
import type {
  ScheduledTaskDetail,
  ScheduledTaskListItem,
} from "@/lib/scheduledTasks/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { Skill } from "@/lib/skills/types";

interface SeedData {
  projects: Project[];
  agents: Agent[];
  automations: (ScheduledTaskListItem & ScheduledTaskDetail)[];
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

function useAutomationExamples(
  enabled: boolean,
  now: number,
  workspace?: WorkspaceSeedState
) {
  // Advance the schedule clock without changing the historical run timestamps.
  const [scheduleTime, setScheduleTime] = useState(now);
  const rows = useMemo(
    () => automations(now, workspace, scheduleTime),
    [now, workspace, scheduleTime]
  );
  useEffect(() => {
    if (!enabled) return;
    const next = Math.min(
      ...rows.map((row) =>
        row.next_run_at ? Date.parse(row.next_run_at) : Infinity
      )
    );
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(
      () => setScheduleTime(Date.now()),
      Math.max(0, next - Date.now())
    );
    return () => window.clearTimeout(timer);
  }, [enabled, rows]);
  return rows;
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
  executeDemo?: SeedRows["executeDemo"]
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
  const tasks = useAutomationExamples(
    enabled.includes("automations"),
    now,
    workspace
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
      ...recordedCatalog({ ...catalog, plugins }, workspace),
      automations: tasks,
    }),
    [catalog, plugins, tasks, workspace]
  );
  const rows = useMemo<SeedRows>(
    () => ({
      ...Object.fromEntries(enabled.map((key) => [key, data[key]])),
      workspace,
      executeDemo,
      marketplaceDemo,
      marketplaces: enabled.includes("plugins") ? marketplaces : undefined,
    }),
    [enabled, data, marketplaces, marketplaceDemo, workspace, executeDemo]
  );
  return { data, enabled, setEnabled, rows, marketplaces };
}
