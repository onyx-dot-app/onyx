"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Modal, Text } from "@opal/components";
import { SvgCheck, SvgEye, SvgX } from "@opal/icons";
import { Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { salesHandoffParts } from "@/lib/playground-sales/utils";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";
import { useUser } from "@/providers/UserProvider";
import SalesActionButton from "@/sections/playground-sales/SalesActionButton";

const SEEN_KEY_PREFIX = "onyx:playground:read-only-explained";

const STILL_WORKS = ["chats", "agents", "copy"] as const;
const PAUSED = ["messages", "uploads", "changes"] as const;

interface ColumnProps {
  title: string | RichStr;
  icon: IconFunctionComponent;
  iconClassName: string;
  items: string[];
}

function Column({ title, icon: Icon, iconClassName, items }: ColumnProps) {
  return (
    <Section alignItems="start" justifyContent="start" gap={0.5} height="auto">
      <Text as="p" font="secondary-action" color="text-03">
        {title}
      </Text>
      {items.map((item) => (
        <Section
          key={item}
          flexDirection="row"
          justifyContent="start"
          gap={0.5}
          height="auto"
        >
          <Icon size={14} className={iconClassName} />
          <Text font="main-ui-body" color="text-04">
            {item}
          </Text>
        </Section>
      ))}
    </Section>
  );
}

/** Explains the read-only week on the first page a user opens after the trial
 * ends, until they dismiss it in this browser. */
/** Whether this user dismissed the explainer in this browser. Unreadable
 * storage counts as not seen, so it shows. */
function seenBefore(key: string): boolean {
  try {
    return localStorage.getItem(key) !== null;
  } catch {
    return false;
  }
}

export default function ReadOnlyExplainer() {
  const t = useTranslations("common.playground.readOnly.explainer");
  const readOnly = usePlaygroundReadOnly();
  const { user } = useUser();
  const handoff = useSalesHandoff("read-only");
  const [openKey, setOpenKey] = useState<string | null>(null);
  const dismissedKey = useRef<string | null>(null);
  const seenKey = user ? `${SEEN_KEY_PREFIX}:${user.id}` : null;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reads the current user's dismissal from local storage when read-only mode starts
  useEffect(() => {
    if (readOnly && seenKey)
      setOpenKey(
        seenKey !== dismissedKey.current && !seenBefore(seenKey)
          ? seenKey
          : null
      );
  }, [readOnly, seenKey]);

  // Gone once the workspace is open again, as after a sales extension.
  if (!readOnly || !seenKey || openKey !== seenKey) return null;
  const { text, action } = salesHandoffParts(t("description"), handoff);
  // Remembered once dismissed, so a reload before that shows it again.
  const close = () => {
    dismissedKey.current = seenKey;
    setOpenKey(null);
    // Best effort: with storage full it shows again on the next visit.
    try {
      localStorage.setItem(seenKey, "1");
    } catch {
      // Nothing to do; the dialog is closed either way.
    }
  };
  return (
    <Modal open onOpenChange={(next) => !next && close()}>
      <Modal.Content width="md">
        <Modal.Header
          icon={SvgEye}
          title={t("title")}
          description={text}
          onClose={close}
        />
        <Modal.Body>
          <Section
            flexDirection="row"
            alignItems="start"
            justifyContent="start"
            gap={1}
            height="auto"
          >
            <Column
              title={t("stillWorks.title")}
              icon={SvgCheck}
              iconClassName="stroke-status-success-05"
              items={STILL_WORKS.map((item) => t(`stillWorks.${item}`))}
            />
            <Column
              title={t("paused.title")}
              icon={SvgX}
              iconClassName="stroke-text-03"
              items={PAUSED.map((item) => t(`paused.${item}`))}
            />
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" onClick={close}>
            {t("continue")}
          </Button>
          {action && (
            <SalesActionButton
              action={{
                ...action,
                onClick: () => {
                  close();
                  action.onClick();
                },
              }}
              prominence="primary"
              size="md"
            />
          )}
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
