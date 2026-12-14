"use client";

import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgXCircle } from "@opal/icons";
import type { RefObject } from "react";
import type { MyAccountState } from "@/lib/integrations/hooks";
import { UsedByText } from "@/sections/plugins/IntegrationConnectButton";

interface MyAccountButtonProps {
  account: MyAccountState;
  focusRef: RefObject<HTMLSpanElement | null>;
}

/** Connect or Disconnect of the admin's own account, in the page header. A
 * required connection has no Disconnect, and one that an installed plugin
 * needs says "Used by". */
export default function MyAccountButton({
  account,
  focusRef,
}: MyAccountButtonProps) {
  const t = useTranslations("admin.integrations.detail.myAccount");
  if (account.kind === "connected") {
    if (account.required) return null;
    if (account.usedByPlugins.length > 0)
      return <UsedByText plugins={account.usedByPlugins} />;
    return (
      <Button
        variant="danger"
        prominence="secondary"
        icon={account.disconnecting ? IconLoader : SvgXCircle}
        disabled={account.disconnecting}
        onClick={account.disconnect}
      >
        {t("disconnect")}
      </Button>
    );
  }
  if (account.kind === "sign_in") {
    return (
      <span ref={focusRef} className="contents">
        <Button
          prominence="secondary"
          icon={account.busy ? IconLoader : SvgPlus}
          disabled={account.busy}
          onClick={account.connect}
        >
          {t("connect")}
        </Button>
      </span>
    );
  }
  return null;
}
