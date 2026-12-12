"use client";

import { useTranslations } from "next-intl";
import { Button, InputTextArea, InputTypeIn, Modal } from "@opal/components";
import { SvgArrowLeft } from "@opal/icons";
import { InputVertical } from "@opal/layouts";

export interface AskByEmailViewProps {
  email: string;
  message: string;
  onMessageChange: (message: string) => void;
  /** True while the lead is being sent. */
  sending: boolean;
  onBack: () => void;
  onSend: () => void;
}

/** The admin's account email and an optional question for sales. The panel
 * owns the draft, so Back keeps it. */
export default function AskByEmailView({
  email,
  message,
  onMessageChange,
  sending,
  onBack,
  onSend,
}: AskByEmailViewProps) {
  const t = useTranslations("common.playground.sales");
  return (
    <>
      <Modal.Body>
        <InputVertical
          withLabel="talk-to-sales-email"
          title={t("email.emailLabel")}
        >
          <InputTypeIn
            id="talk-to-sales-email"
            value={email}
            variant="readOnly"
            onChange={() => {}}
          />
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
            onChange={(event) => onMessageChange(event.target.value)}
            rows={5}
            maxLength={2000}
          />
        </InputVertical>
      </Modal.Body>
      <Modal.Footer>
        <Button prominence="secondary" icon={SvgArrowLeft} onClick={onBack}>
          {t("back")}
        </Button>
        <Button onClick={onSend} disabled={sending}>
          {sending ? t("email.sending") : t("email.send")}
        </Button>
      </Modal.Footer>
    </>
  );
}
