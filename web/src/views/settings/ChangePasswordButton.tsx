"use client";

import { useCallback } from "react";
import { useTranslations } from "next-intl";
import { Formik, Form } from "formik";
import * as Yup from "yup";
import { useSWRConfig } from "swr";
import {
  ConfirmationModalLayout,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { SvgEdit, SvgLock } from "@opal/icons";
import { Button, InputPasswordTypeIn, useCreateModal } from "@opal/components";
import { useUser } from "@/providers/UserProvider";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { ErrorResponseBody } from "@/lib/fetcher";

/** The button that opens the change-password dialog, and the dialog. */
export default function ChangePasswordButton() {
  const t = useTranslations("settings");
  const { authTypeMetadata } = useUser();
  const { mutate } = useSWRConfig();
  const passwordModal = useCreateModal();

  // TODO(auth-refresh): only passwordMinLength is enforced here; the remaining
  // constraints (max length, uppercase, lowercase, digit, special char) will be
  // wired up when this form is refreshed as part of auth-refresh.
  const passwordValidationSchema = Yup.object().shape({
    currentPassword: Yup.string().required(
      t("accounts.passwordModal.validation.currentRequired")
    ),
    newPassword: Yup.string()
      .min(
        authTypeMetadata?.passwordMinLength ?? 0,
        t("accounts.passwordModal.validation.minLength", {
          min: authTypeMetadata?.passwordMinLength ?? 0,
        })
      )
      .required(t("accounts.passwordModal.validation.newRequired")),
    confirmPassword: Yup.string()
      .oneOf(
        [Yup.ref("newPassword")],
        t("accounts.passwordModal.validation.mismatch")
      )
      .required(t("accounts.passwordModal.validation.confirmRequired")),
  });

  const handleChangePassword = useCallback(
    async (values: {
      currentPassword: string;
      newPassword: string;
      confirmPassword: string;
    }) => {
      try {
        const response = await fetch("/api/password/change-password", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            old_password: values.currentPassword,
            new_password: values.newPassword,
          }),
        });

        if (response.ok) {
          passwordModal.toggle(false);
          // The server revoked every token. Clear the cached list first so
          // a failed refetch cannot show revoked tokens.
          await mutate(SWR_KEYS.userPats, [], { revalidate: true });
        } else {
          const errorData: ErrorResponseBody = await response.json();
          toast.error(
            errorData.detail || t("accounts.passwordModal.toasts.updateFailed")
          );
        }
      } catch (error) {
        toast.error(t("accounts.passwordModal.toasts.networkError"));
      }
    },
    [mutate, passwordModal.toggle, t]
  );

  return (
    <>
      <passwordModal.Provider>
        <Formik
          initialValues={{
            currentPassword: "",
            newPassword: "",
            confirmPassword: "",
          }}
          validationSchema={passwordValidationSchema}
          validateOnChange={true}
          validateOnBlur={true}
          onSubmit={() => undefined}
        >
          {({
            values,
            handleChange,
            handleBlur,
            isSubmitting,
            dirty,
            isValid,
            errors,
            touched,
            setSubmitting,
          }) => (
            <Form>
              <ConfirmationModalLayout
                icon={SvgLock}
                title={t("accounts.passwordModal.title")}
                description={t("accounts.passwordModal.description")}
                submit={
                  <Button
                    disabled={isSubmitting || !dirty || !isValid}
                    onClick={async () => {
                      setSubmitting(true);
                      try {
                        await handleChangePassword(values);
                      } finally {
                        setSubmitting(false);
                      }
                    }}
                  >
                    {isSubmitting
                      ? t("accounts.passwordModal.submit.updating")
                      : t("accounts.passwordModal.submit.update")}
                  </Button>
                }
                onClose={() => {
                  passwordModal.toggle(false);
                }}
              >
                <Section gap={4}>
                  <Section gap={1} alignItems="start">
                    <InputVertical
                      withLabel="currentPassword"
                      title={t("accounts.passwordModal.currentPassword.title")}
                    >
                      <InputPasswordTypeIn
                        name="currentPassword"
                        value={values.currentPassword}
                        onChange={handleChange}
                        onBlur={handleBlur}
                        error={
                          touched.currentPassword && !!errors.currentPassword
                        }
                      />
                    </InputVertical>
                  </Section>
                  <Section gap={1} alignItems="start">
                    <InputVertical
                      withLabel="newPassword"
                      title={t("accounts.passwordModal.newPassword.title")}
                    >
                      <InputPasswordTypeIn
                        name="newPassword"
                        value={values.newPassword}
                        onChange={handleChange}
                        onBlur={handleBlur}
                        error={touched.newPassword && !!errors.newPassword}
                      />
                    </InputVertical>
                  </Section>
                  <Section gap={1} alignItems="start">
                    <InputVertical
                      withLabel="confirmPassword"
                      title={t("accounts.passwordModal.confirmPassword.title")}
                    >
                      <InputPasswordTypeIn
                        name="confirmPassword"
                        value={values.confirmPassword}
                        onChange={handleChange}
                        onBlur={handleBlur}
                        error={
                          touched.confirmPassword && !!errors.confirmPassword
                        }
                      />
                    </InputVertical>
                  </Section>
                </Section>
              </ConfirmationModalLayout>
            </Form>
          )}
        </Formik>
      </passwordModal.Provider>

      <Button
        icon={SvgEdit}
        prominence="tertiary"
        size="sm"
        tooltip={t("accounts.password.changeTooltip")}
        tooltipSide="end"
        aria-label={t("accounts.password.changeTooltip")}
        onClick={() => passwordModal.toggle(true)}
        interaction={passwordModal.isOpen ? "hover" : "rest"}
      />
    </>
  );
}
