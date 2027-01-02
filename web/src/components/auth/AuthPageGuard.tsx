"use client";

import { useRef } from "react";
import useOnMount from "@/hooks/useOnMount";
import { useEarlyValues } from "@/lib/auth/hooks";

interface AuthPageGuardProps {
  children: React.ReactNode;
}

/**
 * Holds every auth page. The server's HTML shows before the scripts run. Until
 * then a key press would be lost, and a form would submit natively, with the
 * email or the password in the URL. So the page takes no input until React runs.
 */
export default function AuthPageGuard({ children }: AuthPageGuardProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  useEarlyValues(rootRef);
  const isHydrated = useOnMount();
  return (
    <div ref={rootRef} inert={!isHydrated} className="contents">
      {children}
    </div>
  );
}
