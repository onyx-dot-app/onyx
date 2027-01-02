"use client";

import { useState } from "react";
import { SWRConfig } from "swr";
import { skipRetryOnAuthError } from "@/lib/fetcher";

interface SWRConfigProviderProps {
  /** Data of the document's first render, by SWR key. */
  fallback: Record<string, unknown>;
  children: React.ReactNode;
}

export default function SWRConfigProvider({
  fallback,
  children,
}: SWRConfigProviderProps) {
  // SWR never copies a fallback into its cache, so the first one must stay
  // when a refresh of another page renders the layout without it.
  const [documentFallback] = useState(fallback);
  return (
    <SWRConfig
      value={{
        onErrorRetry: skipRetryOnAuthError,
        fallback: documentFallback,
      }}
    >
      {children}
    </SWRConfig>
  );
}
