import { create } from "zustand";

interface RequiredGateBypassState {
  /** The admin who continued past the gate. */
  userId: string | null;
  /** The Required integrations that were not connected when they continued. */
  integrationIds: ReadonlySet<number>;
  bypass: (userId: string, integrationIds: readonly number[]) => void;
  /** Forgets each integration that no longer blocks, so it blocks again if
   * it comes back. */
  retain: (blockingIds: readonly number[]) => void;
  clear: () => void;
}

const NONE: ReadonlySet<number> = new Set();

/**
 * An admin's choice to continue past the Required gate. It lives in memory
 * only, so a page reload shows the gate again, and it names the integrations
 * it covers, so a new Required integration shows the gate again.
 */
export const useRequiredGateBypass = create<RequiredGateBypassState>()(
  (set) => ({
    userId: null,
    integrationIds: NONE,
    bypass: (userId, integrationIds) =>
      set({ userId, integrationIds: new Set(integrationIds) }),
    retain: (blockingIds) =>
      set((state) => {
        const kept = blockingIds.filter((id) => state.integrationIds.has(id));
        return kept.length === state.integrationIds.size
          ? state
          : { integrationIds: new Set(kept) };
      }),
    clear: () => set({ userId: null, integrationIds: NONE }),
  })
);

/** Whether the admin continued past every integration that blocks now. */
export function isGateBypassed(
  state: Pick<RequiredGateBypassState, "userId" | "integrationIds">,
  userId: string,
  blockingIds: readonly number[]
): boolean {
  return (
    state.userId === userId &&
    blockingIds.length > 0 &&
    blockingIds.every((id) => state.integrationIds.has(id))
  );
}
