"use client";

import { useEffect, useEffectEvent, useRef } from "react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { Button, Modal } from "@opal/components";
import { SvgArrowLeft } from "@opal/icons";
import { getCalApi, type CalApi } from "@/lib/calcom/embed";
import type { SalesSource } from "@/lib/playground-sales/types";

const NAMESPACE = "playground-sales";

export interface BookCallViewProps {
  /** cal.com's "<team or user>/<event>" booking link. */
  calLink: string;
  email: string;
  source: SalesSource;
  onBack: () => void;
  onBooked: () => void;
}

/** The cal.com booking page, embedded as it is, with the admin's email
 * filled in. Calls `onBooked` once a call is booked. */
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
  const { resolvedTheme } = useTheme();
  const theme = resolvedTheme === "dark" ? "dark" : "light";
  const booked = useEffectEvent(() => onBooked());
  const initialTheme = useEffectEvent(() => theme);

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    let cancelled = false;
    const listener = { action: "bookingSuccessful", callback: () => booked() };
    void getCalApi(NAMESPACE).then((cal) => {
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
    });
    return () => {
      cancelled = true;
      api.current?.("off", listener);
      api.current = null;
      element.replaceChildren();
    };
  }, [calLink, email, source]);

  // A theme change restyles the page in place, keeping what was picked.
  useEffect(() => {
    api.current?.("ui", { theme });
  }, [theme]);

  return (
    <>
      <Modal.Body padding={0} alignItems="stretch">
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
