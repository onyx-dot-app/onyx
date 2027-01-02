"use client";

import { useTranslations } from "next-intl";
import { Button, Modal } from "@opal/components";
import { SvgCheckCircle } from "@opal/icons";
import { Content } from "@opal/layouts";

export interface SalesConfirmationProps {
  /** After a booked call, or after a sent question. */
  copy: "booked" | "sent";
  email: string;
  onDone: () => void;
}

/** What happens next, after a booked call or a sent question. */
export default function SalesConfirmation({
  copy,
  email,
  onDone,
}: SalesConfirmationProps) {
  const t = useTranslations("common.playground.sales");
  return (
    <>
      <Modal.Body>
        <Content
          font="heading-section"
          icon={SvgCheckCircle}
          color="success"
          title={t(`${copy}.title`)}
          description={t(`${copy}.description`, { email })}
        />
      </Modal.Body>
      <Modal.Footer>
        <Button onClick={onDone}>{t("done")}</Button>
      </Modal.Footer>
    </>
  );
}
