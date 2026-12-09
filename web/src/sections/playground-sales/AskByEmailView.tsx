"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, InputTextArea, InputTypeIn, Modal } from "@opal/components";
import { SvgArrowLeft } from "@opal/icons";
import { InputVertical, toast } from "@opal/layouts";
import { sendSalesLead } from "@/lib/playground-sales/svc";
import type { SalesSource } from "@/lib/playground-sales/types";

export interface AskByEmailViewProps {
  email: string;
  source: SalesSource;
  onBack: () => void;
  onSent: () => void;
}

/** The admin's account email and an optional question, sent to sales. */
export default function AskByEmailView({
  email,
  source,
  onBack,
  onSent,
}: AskByEmailViewProps) {
  const t = useTranslations("common.playground.sales");
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);

  async function send() {
    setSending(true);
    try {
      await sendSalesLead({
        kind: "email",
        message: message.trim() || undefined,
        source,
      });
      onSent();
    } catch {
      toast.error(t("email.sendFailed"));
    } finally {
      setSending(false);
    }
  }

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
        <Button prominence="secondary" icon={SvgArrowLeft} onClick={onBack}>
          {t("back")}
        </Button>
        <Button onClick={send} disabled={sending}>
          {sending ? t("email.sending") : t("email.send")}
        </Button>
      </Modal.Footer>
    </>
  );
}
