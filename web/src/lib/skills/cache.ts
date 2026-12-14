import type { Cache, ScopedMutator } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";

const SKILL_LIST_KEYS = [
  SWR_KEYS.userSkills,
  SWR_KEYS.chatSkills,
  SWR_KEYS.skillLimitUsers,
  SWR_KEYS.integrations,
] as const;

/** Fetches the lists that a skill change can make stale: the user's skills,
 * the chat skills that the `/` menu offers, the users past the skill limit
 * that the admin banner shows, and the user's integrations, whose rows name
 * the installed plugins that need them. */
export async function refreshSkillLists(mutate: ScopedMutator): Promise<void> {
  await Promise.all(SKILL_LIST_KEYS.map((key) => mutate(key)));
}

/** Fetches the skill lists and everything cached about each skill in
 * `skillIds` (its detail, preview, editor and versions), after a change
 * that did not go through the skill pages, such as a chat tool call. */
export async function refreshChangedSkills(
  mutate: ScopedMutator,
  skillIds: readonly string[]
): Promise<void> {
  const prefixes = skillIds.map((id) => SWR_KEYS.userSkill(id));
  await Promise.all([
    refreshSkillLists(mutate),
    mutate(
      (key) =>
        typeof key === "string" &&
        prefixes.some(
          (prefix) =>
            key === prefix ||
            key.startsWith(`${prefix}/`) ||
            key.startsWith(`${prefix}?`)
        )
    ),
  ]);
}

/** Refreshes the skill lists and tells whether each loaded list fetched. A
 * failed fetch does not reject SWR's `mutate`; it sets the key's error. */
export async function refreshSkillListsChecked(
  mutate: ScopedMutator,
  cache: Cache
): Promise<boolean> {
  try {
    await refreshSkillLists(mutate);
  } catch {
    return false;
  }
  return SKILL_LIST_KEYS.every((key) => cache.get(key)?.error === undefined);
}
