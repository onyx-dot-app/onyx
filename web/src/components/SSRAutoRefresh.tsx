"use client";

import { useNavigation } from "@opal/navigation";
import { useEffect } from "react";

// NOTE: this is causing crashes due to `ECONNRESET` and `UND_ERR_SOCKET`
// during the server-side fetch. Should not be used until this is resolved.
// export function SSRAutoRefresh({ refreshFreq = 5 }: { refreshFreq?: number }) {
//   // Helper which automatically refreshes a SSR page X seconds
//   const router = useRouter();

export function InstantSSRAutoRefresh() {
  const navigation = useNavigation();

  useEffect(() => {
    navigation.refresh();
  }, [navigation]);

  return <></>;
}
