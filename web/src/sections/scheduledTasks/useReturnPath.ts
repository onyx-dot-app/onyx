"use client";

import { usePathname, useSearchParams } from "@opal/navigation";
import { locationKey } from "@/lib/routes";

/** Where a sign-in returns: this page with its query, such as a template. */
export function useReturnPath(): string {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  return locationKey(pathname, searchParams.toString());
}
