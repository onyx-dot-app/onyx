import { agents, integrations, automations, skills } from "./catalogExamples";
import { chatExamples } from "./chatExamples";
import { createContext, useContext, useMemo, useState } from "react";
import type { Agent } from "@/lib/agents/types";
import type { ChatSession } from "@/app/app/types";
import type { Project } from "@/lib/projects/types";
import type { ScheduledTaskListItem } from "@/lib/scheduledTasks/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { Skill } from "@/lib/skills/types";

interface SeedData {
  chats: ChatSession[];
  projects: Project[];
  agents: Agent[];
  automations: ScheduledTaskListItem[];
  skills: Skill[];
  integrations: MemberIntegration[];
  plugins: Skill[];
}

export type Collection = keyof SeedData;
export const SeedContext = createContext<Partial<SeedData>>({});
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

export function useExamples(id: string | undefined) {
  const [enabled, setEnabled] = useState<Collection[]>([]);
  const [now] = useState(Date.now);
  const data = useMemo(() => {
    const { sessions, projects } = chatExamples(now, id ?? "");
    return {
      chats: sessions,
      projects,
      agents,
      automations: automations(now),
      skills: skills.filter((s) => s.kind === "skill"),
      plugins: skills.filter((s) => s.kind === "plugin"),
      integrations,
    };
  }, [id, now]);
  const rows = useMemo(
    () => Object.fromEntries(enabled.map((key) => [key, data[key]])),
    [enabled, data]
  );
  return { data, enabled, setEnabled, rows };
}
