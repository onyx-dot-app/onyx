"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputTextArea,
  InputTypeIn,
  Modal,
  SelectCard,
} from "@opal/components";
import {
  SvgArrowLeft,
  SvgCheckCircle,
  SvgHeadsetMic,
  SvgMail,
} from "@opal/icons";
import {
  Content,
  ContentAction,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { useSalesChoices } from "@/lib/playground-sales/hooks";
import { sendSalesLead } from "@/lib/playground-sales/svc";
import type { SalesSource } from "@/lib/playground-sales/types";
import { useUser } from "@/providers/UserProvider";

type PanelView = "choose" | "email" | "sent";

interface TalkToSalesViewsProps {
  source: SalesSource;
  onClose: () => void;
}

/** The panel's steps. The modal's owner mounts them each time the panel
 * opens, so it starts on the choices. */
function TalkToSalesViews({ source, onClose }: TalkToSalesViewsProps) {
  const t = useTranslations("common.playground.sales");
  const { user } = useUser();
  const choices = useSalesChoices();
  const [view, setView] = useState<PanelView>("choose");
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const email = user?.email ?? "";

  async function send() {
    setSending(true);
    try {
      await sendSalesLead({
        kind: "email",
        message: message.trim() || undefined,
        source,
      });
      setView("sent");
    } catch {
      toast.error(t("email.sendFailed"));
    } finally {
      setSending(false);
    }
  }

  if (view === "sent") {
    return (
      <>
        <Modal.Body>
          <Content
            font="heading-section"
            icon={SvgCheckCircle}
            color="success"
            title={t("sent.title")}
            description={t("sent.description", { email })}
          />
        </Modal.Body>
        <Modal.Footer>
          <Button onClick={onClose}>{t("sent.done")}</Button>
        </Modal.Footer>
      </>
    );
  }

  if (view === "email") {
    return (
      <>
        <Modal.Body>
          <InputVertical title={t("email.emailLabel")}>
            <InputTypeIn value={email} variant="readOnly" onChange={() => {}} />
          </InputVertical>
          <InputVertical
            withLabel="talk-to-sales-message"
            title={t("email.messageLabel")}
            suffix="optional"
          >
            <InputTextArea
              id="talk-to-sales-message"
              placeholder={t("email.messagePlaceholder")}
              value={message}
              onChange={(event) => setMessage(event.target.value)}
              rows={5}
              maxLength={2000}
            />
          </InputVertical>
        </Modal.Body>
        <Modal.Footer>
          <Button
            prominence="secondary"
            icon={SvgArrowLeft}
            onClick={() => setView("choose")}
          >
            {t("back")}
          </Button>
          <Button onClick={send} disabled={sending}>
            {sending ? t("email.sending") : t("email.send")}
          </Button>
        </Modal.Footer>
      </>
    );
  }

  return (
    <Modal.Body>
      <Section gap={0.5} alignItems="stretch">
        {choices.email && (
          <SelectCard
            state="empty"
            padding={3}
            rounding={4}
            onClick={() => setView("email")}
            role="button"
            aria-label={t("choose.email.title")}
          >
            <ContentAction
              font="main-content-emphasis"
              icon={SvgMail}
              title={t("choose.email.title")}
              description={t("choose.email.description")}
              padding={1}
            />
          </SelectCard>
        )}
      </Section>
    </Modal.Body>
  );
}

export interface TalkToSalesPanelProps {
  /** Where the panel was opened, sent with the lead. */
  source: SalesSource;
  onClose: () => void;
}

/** Talk to sales, as a panel that slides in from the end edge: the admin asks
 * sales by email and sees a confirmation. Render it inside a
 * `useCreateModal` owner, which mounts it while it is open. */
export default function TalkToSalesPanel({
  source,
  onClose,
}: TalkToSalesPanelProps) {
  const t = useTranslations("common.playground.sales");
  return (
    <Modal open onOpenChange={(open) => !open && onClose()}>
      <Modal.Content placement="end">
        <Modal.Header
          icon={SvgHeadsetMic}
          title={t("panel.title")}
          description={t("panel.description")}
          onClose={onClose}
        />
        <TalkToSalesViews source={source} onClose={onClose} />
      </Modal.Content>
    </Modal>
  );
}
