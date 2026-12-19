"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { BasicModalFooter, Button, Modal } from "@opal/components";
import { SvgKey } from "@opal/icons";
import { InputErrorText } from "@opal/layouts";
import { saveUserConnection } from "@/lib/integrations/svc";
import type { MemberIntegration } from "@/lib/integrations/types";
import CredentialFieldInputs from "@/sections/integrations/CredentialFieldInputs";
import { fetchErrorDetail } from "@/lib/fetcher";

interface IntegrationCredentialsModalProps {
  integration: MemberIntegration;
  onClose: () => void;
  onConnected: () => void;
  /** The verb of the control that opened the form, for its title and
   * button. @default "connect" */
  verb?: CredentialsVerb;
}

/** Connect, Reconnect an expired sign-in, or Finish setup of the user's own
 * integration. */
export type CredentialsVerb = "connect" | "reconnect" | "finishSetup";

export default function IntegrationCredentialsModal({
  integration,
  onClose,
  onConnected,
  verb = "connect",
}: IntegrationCredentialsModalProps) {
  const t = useTranslations("plugins.member.credentials");
  const [values, setValues] = useState<Record<string, string>>({});
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  // The service refused the values, shown under the last field, or alone
  // with no field, so the dialog stays open over the page.
  const [refused, setRefused] = useState<string | null>(null);
  const fields = integration.credential_fields;
  const contentRef = useRef<HTMLDivElement>(null);

  async function submit() {
    if (fields.some((field) => !values[field.key]?.trim())) {
      setShowErrors(true);
      return;
    }
    setBusy(true);
    setRefused(null);
    try {
      const status = await saveUserConnection(
        integration.id,
        Object.fromEntries(
          fields.map((field) => [field.key, values[field.key] ?? ""])
        )
      );
      if (status.state !== "connected") {
        setRefused(status.reason ?? t("failed"));
        return;
      }
      onConnected();
    } catch (error) {
      setRefused(fetchErrorDetail(error) ?? t("failed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal open onOpenChange={(open) => !open && !busy && onClose()}>
      <Modal.Content
        ref={contentRef}
        width="sm"
        preventAccidentalClose={false}
        onOpenAutoFocus={(event) => {
          const input = contentRef.current?.querySelector("input");
          if (!input) return;
          event.preventDefault();
          input.focus();
        }}
        onKeyDown={(event) => {
          if (
            event.key === "Enter" &&
            !event.nativeEvent.isComposing &&
            event.target instanceof HTMLInputElement &&
            !busy
          ) {
            event.preventDefault();
            void submit();
          }
        }}
      >
        <Modal.Header
          icon={SvgKey}
          title={t("title", { name: integration.name, verb })}
          description={t("description", {
            fields:
              fields.length === 1 && fields[0]?.key === "api_key"
                ? "api_key"
                : "other",
          })}
          onClose={busy ? undefined : onClose}
        />
        <Modal.Body padding={4} gap={4} alignItems="stretch">
          <CredentialFieldInputs
            fields={fields}
            values={values}
            onChange={(next) => {
              setValues(next);
              setRefused(null);
            }}
            disabled={busy}
            error={(field) =>
              showErrors && !values[field.key]?.trim()
                ? t("required")
                : field === fields[fields.length - 1]
                  ? (refused ?? undefined)
                  : undefined
            }
          />
          {fields.length === 0 && refused !== null && (
            <InputErrorText type="error">{refused}</InputErrorText>
          )}
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button prominence="secondary" disabled={busy} onClick={onClose}>
                {t("cancel.label")}
              </Button>
            }
            submit={
              <Button disabled={busy} onClick={() => void submit()}>
                {busy ? t("submit.pendingLabel") : t("submit.label", { verb })}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
