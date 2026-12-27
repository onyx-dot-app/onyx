import type { ReactNode } from "react";
import { Section } from "@opal/layouts";

/** A full-tab page: a centered column, as Onyx's settings pages lay out. */
export function TabPage({ children }: { children: ReactNode }) {
  return (
    <div className="mx-auto w-full max-w-[560px] px-6 py-12">
      <Section gap={6} justifyContent="start" alignItems="stretch" height="fit">
        {children}
      </Section>
    </div>
  );
}
