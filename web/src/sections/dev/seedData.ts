import { createContext, useContext, useMemo } from "react";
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
