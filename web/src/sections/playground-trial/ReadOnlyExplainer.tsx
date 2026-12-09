"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Modal, Text } from "@opal/components";
import { SvgCheck, SvgEye, SvgX } from "@opal/icons";
import { Section } from "@opal/layouts";
import type { IconFunctionComponent } from "@opal/types";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";
import { useUser } from "@/providers/UserProvider";

const SEEN_KEY_PREFIX = "onyx:playground:read-only-explained";

const STILL_WORKS = ["chats", "agents", "copy"] as const;
const PAUSED = ["messages", "uploads", "changes"] as const;

interface ColumnProps {
  title: string;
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
export default function ReadOnlyExplainer() {
  const t = useTranslations("common.playground.readOnly.explainer");
  const readOnly = usePlaygroundReadOnly();
  const { user } = useUser();
  const handoff = useSalesHandoff("read-only");
  const [open, setOpen] = useState(false);
  const seenKey = user ? `${SEEN_KEY_PREFIX}:${user.id}` : null;

  useEffect(() => {
    if (readOnly && seenKey && !localStorage.getItem(seenKey)) setOpen(true);
  }, [readOnly, seenKey]);

  if (!open) return null;
  // Remembered once dismissed, so a reload before that shows it again.
  const close = () => {
    if (seenKey) localStorage.setItem(seenKey, "1");
    setOpen(false);
  };
  return (
    <Modal open onOpenChange={(next) => !next && close()}>
      <Modal.Content width="md">
        <Modal.Header
          icon={SvgEye}
          title={t("title")}
          description={
            handoff.kind === "askAdmin" ? t("askAdmin") : t("description")
          }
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
          {handoff.kind === "panel" && (
            <Button
              icon={handoff.action.icon}
              onClick={() => {
                close();
                handoff.action.onClick();
              }}
            >
              {handoff.action.label}
            </Button>
          )}
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
