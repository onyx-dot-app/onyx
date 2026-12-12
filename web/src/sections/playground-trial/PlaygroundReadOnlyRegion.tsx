"use client";

import { ReadOnlyRegion } from "@opal/components";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";

export interface PlaygroundReadOnlyRegionProps {
  /** A page that locks its own controls, such as a chat, stays as it is. */
  exempt?: boolean;
  children: React.ReactNode;
}

/**
 * A page in the playground's read-only week: readable, copyable and
 * navigable, with its input fields turned off. The server refuses every
 * change; a button that still sends one gets the refusal toast.
 */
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
