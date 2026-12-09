"use client";

import { ReadOnlyRegion } from "@opal/components";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";

export interface PlaygroundReadOnlyRegionProps {
  /** A page that locks its own controls, such as a chat, stays as it is. */
  exempt?: boolean;
  children: React.ReactNode;
}

/** A page in the playground's read-only week: readable and copyable, with its
 * form controls disabled. The server refuses every change anyway; this shows
 * it before a click. */
export default function PlaygroundReadOnlyRegion({
  exempt = false,
  children,
}: PlaygroundReadOnlyRegionProps) {
  const readOnly = usePlaygroundReadOnly();
  return (
    <ReadOnlyRegion readOnly={readOnly && !exempt} readable>
      {children}
    </ReadOnlyRegion>
  );
}
