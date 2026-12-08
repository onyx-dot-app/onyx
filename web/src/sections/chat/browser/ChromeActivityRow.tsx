"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, LineItemButton } from "@opal/components";
import { SvgGlobe } from "@opal/icons";
import { toast } from "@opal/layouts";
import type { IconProps } from "@opal/types";
import { stopChromeShare } from "@/lib/chat/browser/api";
import type { ChromeBrowserState } from "@/lib/chat/browser/types";

type ChromeGrant = NonNullable<ChromeBrowserState["grant"]>;

/** The globe with a small green dot: the chat uses the user's Chrome now. */
function LiveChromeIcon(props: IconProps) {
  return (
    <span className="relative inline-block">
      <SvgGlobe {...props} />
      <span
        aria-hidden
        className="absolute -end-0.5 -top-0.5 size-1.5 rounded-full bg-status-success-05"
      />
    </span>
  );
}

function hostOf(url: string): string {
  try {
    return new URL(url).host.replace(/^www\./, "");
  } catch {
    return "";
  }
}

interface ChromeActivityRowProps {
  sessionId: string;
  grant: ChromeGrant;
  // Reads the chat's Chrome state again
  onChange: () => Promise<void>;
}

/**
 * The chat's use of the user's own Chrome in the activity card: the agent's
 * tab and Stop. A tab on a site that the chat may not use reports no page
 * details.
 */
export function ChromeActivityRow({
  sessionId,
  grant,
  onChange,
}: ChromeActivityRowProps) {
  const t = useTranslations("chat.activity.chrome");
  const [stopping, setStopping] = useState(false);
  const tab = grant.tabs.find((candidate) => candidate.id === grant.current);
  const host = tab ? hostOf(tab.url) : "";

  async function stop() {
    setStopping(true);
    try {
      await stopChromeShare(sessionId);
      await onChange();
    } catch {
      toast.error(t("stopError"));
    } finally {
      setStopping(false);
    }
  }

  return (
    <LineItemButton
      icon={LiveChromeIcon}
      title={tab ? tab.title || host || t("hidden") : t("ready")}
      titleMaxLines={1}
      description={host ? t("where", { host }) : t("whereOnly")}
      descriptionMaxLines={1}
      presentational
      rightChildren={
        <Button
          prominence="secondary"
          size="sm"
          disabled={stopping}
          aria-label={t("stop")}
          onClick={() => void stop()}
        >
          {t("stopButton")}
        </Button>
      }
    />
  );
}
