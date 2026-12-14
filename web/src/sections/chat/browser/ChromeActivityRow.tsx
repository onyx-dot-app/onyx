"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import {
  SvgExternalLink,
  SvgGlobe,
  SvgMonitor,
  SvgStopCircle,
} from "@opal/icons";
import { ContentAction, Section, toast } from "@opal/layouts";
import type { IconProps } from "@opal/types";
import {
  setChromeSwitch,
  showChromeTab,
  stopChromeShare,
} from "@/lib/chat/browser/api";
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
 * tab, a button that brings it to the front in Chrome, and Stop. A tab on a
 * site that the chat may not use reports no page details.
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

  async function show() {
    try {
      await showChromeTab(sessionId);
    } catch {
      toast.error(t("showError"));
    }
  }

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
    <ContentAction
      icon={LiveChromeIcon}
      title={tab ? tab.title || host || t("hidden") : t("ready")}
      titleMaxLines={1}
      description={host ? t("where", { host }) : t("whereOnly")}
      descriptionMaxLines={1}
      rightChildren={
        <Section
          flexDirection="row"
          gap={0.25}
          width="auto"
          height="auto"
          alignItems="center"
        >
          {tab && (
            <Button
              icon={SvgExternalLink}
              prominence="tertiary"
              size="sm"
              tooltip={t("show")}
              aria-label={t("show")}
              onClick={() => void show()}
            />
          )}
          <Button
            icon={SvgStopCircle}
            prominence="tertiary"
            size="sm"
            disabled={stopping}
            tooltip={t("stop")}
            aria-label={t("stop")}
            onClick={() => void stop()}
          />
        </Section>
      }
    />
  );
}

interface ChromeMissingRowProps {
  sessionId: string;
  // Reads the chat's Chrome state again
  onChange: () => Promise<void>;
}

/**
 * The chat's "Your Chrome" switch is on, but no Chrome is connected: the
 * extension is not installed, is off, or is not signed in. The row says how
 * to connect, and turns the switch off for the sandbox's browser.
 */
export function ChromeMissingRow({
  sessionId,
  onChange,
}: ChromeMissingRowProps) {
  const t = useTranslations("chat.activity.chrome.missing");
  const [busy, setBusy] = useState(false);

  async function turnOff() {
    setBusy(true);
    try {
      await setChromeSwitch(sessionId, false);
      await onChange();
    } catch {
      toast.error(t("error"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ContentAction
      icon={SvgMonitor}
      title={t("title")}
      titleMaxLines={1}
      description={t("description")}
      descriptionMaxLines={2}
      rightChildren={
        <Button
          prominence="secondary"
          size="sm"
          disabled={busy}
          onClick={() => void turnOff()}
        >
          {t("turnOff")}
        </Button>
      }
    />
  );
}
