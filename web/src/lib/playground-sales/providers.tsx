"use client";

import type { Route } from "next";
import { Suspense, useCallback, useEffect, useState } from "react";
import { useCreateModal } from "@opal/components";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import {
  SalesPanelContext,
  useSalesHandoff,
} from "@/lib/playground-sales/hooks";
import {
  SALES_PANEL_PARAM,
  isSalesSource,
  type SalesSource,
} from "@/lib/playground-sales/types";
import { useSettings } from "@/lib/settings/hooks";
import { useUser } from "@/providers/UserProvider";
import TalkToSalesPanel from "@/sections/playground-sales/TalkToSalesPanel";

/** Opens the panel from `?talk-to-sales=<source>` for an admin, once the user
 * is known, then drops the parameter. A member gets nothing. */
function ConsumeDeepLink({ requested }: { requested: string }) {
  const params = useSearchParams();
  const pathname = usePathname();
  const navigation = useNavigation();
  const { isLoading } = useSettings();
  const { userResolution } = useUser();
  const source = isSalesSource(requested) ? requested : "deep-link";
  const handoff = useSalesHandoff(source);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- acts on the URL deep link once the user loads, then strips it from the router URL
  useEffect(() => {
    if (isLoading || userResolution !== "resolved") return;
    if (handoff.kind === "panel") handoff.action.onClick();
    const rest = new URLSearchParams(params);
    rest.delete(SALES_PANEL_PARAM);
    const query = rest.toString();
    navigation.go((query ? `${pathname}?${query}` : pathname) as Route, {
      replace: true,
      shallow: true,
    });
  }, [isLoading, userResolution, handoff, params, pathname, navigation]);

  return null;
}

function SalesPanelDeepLink() {
  const requested = useSearchParams().get(SALES_PANEL_PARAM);
  return requested === null ? null : <ConsumeDeepLink requested={requested} />;
}

/** The app-wide Talk to sales panel: any page opens it through
 * `useSalesHandoff(source).action`. Only the playground mounts it. */
export function SalesPanelProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const { is_playground } = useSettings();
  const modal = useCreateModal();
  const { toggle } = modal;
  const [source, setSource] = useState<SalesSource>("corner");
  const open = useCallback(
    (from: SalesSource) => {
      setSource(from);
      toggle(true);
    },
    [toggle]
  );

  return (
    <SalesPanelContext.Provider value={open}>
      {children}
      {is_playground && (
        <>
          <Suspense fallback={null}>
            <SalesPanelDeepLink />
          </Suspense>
          <modal.Provider>
            <TalkToSalesPanel source={source} onClose={() => toggle(false)} />
          </modal.Provider>
        </>
      )}
    </SalesPanelContext.Provider>
  );
}
