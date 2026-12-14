import { SvgHeadsetMic } from "@opal/icons";
import type { SalesHandoff } from "@/lib/playground-sales/types";

/** An admin's handoff: Talk to sales opens the panel through `onClick`. */
export function panelHandoff(onClick: () => void): SalesHandoff {
  return {
    kind: "panel",
    withTail: (sentence) => `${sentence} Talk to sales.`,
    action: { icon: SvgHeadsetMic, label: "Talk to sales", onClick },
  };
}

/** A member's handoff. */
export const ASK_ADMIN_HANDOFF: SalesHandoff = {
  kind: "askAdmin",
  withTail: (sentence) => `${sentence} Contact your admin.`,
};

/** Off the playground, or nothing set up. */
export const NO_HANDOFF: SalesHandoff = { kind: "none" };
