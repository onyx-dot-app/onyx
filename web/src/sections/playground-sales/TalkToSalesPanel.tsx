"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Modal, SelectCard } from "@opal/components";
import { SvgCalendar, SvgHeadsetMic, SvgMail } from "@opal/icons";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { ContentAction, Section, toast } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { useSalesChoices } from "@/lib/playground-sales/hooks";
import { sendSalesLead } from "@/lib/playground-sales/svc";
import type { SalesSource } from "@/lib/playground-sales/types";
import { useUser } from "@/providers/UserProvider";
import AskByEmailView from "@/sections/playground-sales/AskByEmailView";
import BookCallView from "@/sections/playground-sales/BookCallView";
import SalesConfirmation from "@/sections/playground-sales/SalesConfirmation";

type PanelView = "choose" | "call" | "email" | "booked" | "sent";

interface ChoiceProps {
  icon: IconFunctionComponent;
  title: string | RichStr;
  description: string | RichStr;
  onClick: () => void;
}

function Choice({ icon, title, description, onClick }: ChoiceProps) {
  return (
    <SelectCard
      state="empty"
      padding={3}
      rounding={4}
      onClick={onClick}
      role="button"
      aria-label={toPlainString(title)}
    >
      <ContentAction
        font="main-content-emphasis"
        icon={icon}
        title={title}
        description={description}
        padding={1}
      />
    </SelectCard>
  );
}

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

  async function sendEmail() {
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

  function booked() {
    setView("booked");
    // The booking is made on cal.com; the lead email is extra context for
    // sales, so a failure here does not undo it.
    if (choices.email) {
      void sendSalesLead({ kind: "call", source }).catch(() => undefined);
    }
  }

  if (view === "booked" || view === "sent") {
    return <SalesConfirmation copy={view} email={email} onDone={onClose} />;
  }
  if (view === "email") {
    return (
      <AskByEmailView
        email={email}
        message={message}
        onMessageChange={setMessage}
        sending={sending}
        onBack={() => setView("choose")}
        onSend={sendEmail}
      />
    );
  }
  if (view === "call" && choices.calLink) {
    return (
      <BookCallView
        calLink={choices.calLink}
        email={email}
        source={source}
        onBack={() => setView("choose")}
        onBooked={booked}
      />
    );
  }
  return (
    <Modal.Body>
      <Section gap={0.5} alignItems="stretch">
        {choices.calLink && (
          <Choice
            icon={SvgCalendar}
            title={t("choose.call.title")}
            description={t("choose.call.description")}
            onClick={() => setView("call")}
          />
        )}
        {choices.email && (
          <Choice
            icon={SvgMail}
            title={t("choose.email.title")}
            description={t("choose.email.description")}
            onClick={() => setView("email")}
          />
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

/** Talk to sales, as a panel that slides in from the end edge: book a call on
 * the cal.com page or ask by email, then a confirmation. Render it inside a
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
