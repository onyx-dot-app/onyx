import { agents, integrations, automations, skills } from "./catalogExamples";
import { marketplaceExamples } from "./marketplaceExamples";
import type { MarketplaceDetail } from "@/lib/marketplaces/types";
import { chatExamples } from "./chatExamples";
import { createContext, useContext, useEffect, useMemo, useState } from "react";
import type { Agent } from "@/lib/agents/types";
import type { Project } from "@/lib/projects/types";
import type { ScheduledTaskListItem } from "@/lib/scheduledTasks/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { Skill } from "@/lib/skills/types";

interface SeedData {
  projects: Project[];
  agents: Agent[];
  automations: ScheduledTaskListItem[];
  skills: Skill[];
  integrations: MemberIntegration[];
  plugins: Skill[];
}

export type Collection = keyof SeedData;
type SeedRows = Partial<SeedData> & { marketplaces?: MarketplaceDetail[] };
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

function useAutomationExamples(enabled: boolean, now: number) {
  const [rows, setRows] = useState(() => automations(now));
  useEffect(() => {
    if (!enabled) return;
    const next = Math.min(
      ...rows.map((row) =>
        row.next_run_at ? Date.parse(row.next_run_at) : Infinity
      )
    );
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(
      () => {
        const current = Date.now();
        const upcoming = new Map(
          automations(current).map(({ id, next_run_at, next_runs }) => [
            id,
            { next_run_at, next_runs },
          ])
        );
        setRows(
          rows.map((row) =>
            row.next_run_at && Date.parse(row.next_run_at) <= current
              ? { ...row, ...upcoming.get(row.id) }
              : row
          )
        );
      },
      Math.max(0, next - Date.now())
    );
    return () => window.clearTimeout(timer);
  }, [enabled, rows]);
  return rows;
}

export function useExamples(id: string | undefined, canManagePlugins = false) {
  const [enabled, setEnabled] = useState<Collection[]>([]);
  const [now] = useState(Date.now);
  const tasks = useAutomationExamples(enabled.includes("automations"), now);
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
  const data = useMemo(
    () => ({ ...catalog, automations: tasks }),
    [catalog, tasks]
  );
  const marketplaces = useMemo(
    () => marketplaceExamples(catalog.plugins, now, canManagePlugins),
    [catalog.plugins, now, canManagePlugins]
  );
  const rows = useMemo<SeedRows>(
    () => ({
      ...Object.fromEntries(enabled.map((key) => [key, data[key]])),
      marketplaces: enabled.includes("plugins") ? marketplaces : undefined,
    }),
    [enabled, data, marketplaces]
  );
  return { data, enabled, setEnabled, rows, marketplaces };
}
