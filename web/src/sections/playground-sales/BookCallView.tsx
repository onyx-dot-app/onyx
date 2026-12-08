"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { Button, Modal, Text } from "@opal/components";
import { SvgArrowLeft, SvgExternalLink } from "@opal/icons";
import { Section } from "@opal/layouts";
import { getCalApi, type CalApi } from "@/lib/calcom/embed";
import type { SalesSource } from "@/lib/playground-sales/types";

const NAMESPACE = "playground-sales";
const CAL_BASE_URL = "https://cal.com";

export interface BookCallViewProps {
  /** cal.com's "<team or user>/<event>" booking link. */
  calLink: string;
  email: string;
  source: SalesSource;
  onBack: () => void;
  onBooked: () => void;
}

/** The cal.com booking page, embedded as it is, with the admin's email
 * filled in. Calls `onBooked` once a call is booked. When cal.com's script
 * does not load, it links to the booking page instead. */
export default function BookCallView({
  calLink,
  email,
  source,
  onBack,
  onBooked,
}: BookCallViewProps) {
  const t = useTranslations("common.playground.sales");
  const container = useRef<HTMLDivElement>(null);
  const api = useRef<CalApi | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const { resolvedTheme } = useTheme();
  const theme = resolvedTheme === "dark" ? "dark" : "light";
  const booked = useEffectEvent(() => onBooked());
  const initialTheme = useEffectEvent(() => theme);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- loads the cal.com inline embed into the container and removes it on cleanup
  useEffect(() => {
    const element = container.current;
    if (!element) return;
    let cancelled = false;
    const listener = { action: "bookingSuccessful", callback: () => booked() };
    getCalApi(NAMESPACE).then(
      (cal) => {
        if (cancelled) return;
        api.current = cal;
        cal("on", listener);
        cal("inline", {
          elementOrSelector: element,
          calLink,
          config: {
            layout: "month_view",
            theme: initialTheme(),
            email,
            "metadata[source]": source,
          },
        });
      },
      () => {
        if (!cancelled) setLoadFailed(true);
      }
    );
    return () => {
      cancelled = true;
      api.current?.("off", listener);
      api.current = null;
      element.replaceChildren();
    };
  }, [calLink, email, source]);

  // A theme change restyles the page in place, keeping what was picked.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the theme to the cal.com embed
  useEffect(() => {
    api.current?.("ui", { theme });
  }, [theme]);

  return (
    <>
      <Modal.Body padding={0} alignItems="stretch">
        {loadFailed && (
          <Section padding={4} gap={0.75} alignItems="start" height="auto">
            <Text as="p" font="main-ui-body" color="text-03">
              {t("call.loadFailed")}
            </Text>
            <Button
              prominence="secondary"
              rightIcon={SvgExternalLink}
              href={`${CAL_BASE_URL}/${calLink}`}
              target="_blank"
            >
              {t("call.openPage")}
            </Button>
          </Section>
        )}
        <div ref={container} className="w-full" />
      </Modal.Body>
      <Modal.Footer>
        <Button prominence="secondary" icon={SvgArrowLeft} onClick={onBack}>
          {t("back")}
        </Button>
      </Modal.Footer>
    </>
  );
}
