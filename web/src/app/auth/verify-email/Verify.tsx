"use client";

import { NavLink, useNavigation, useSearchParams } from "@opal/navigation";
import { useState } from "react";
import { Button, Text } from "@opal/components";
import { InputVertical } from "@opal/layouts";
import { Form, Formik, type FormikHelpers } from "formik";
import * as Yup from "yup";
import { useTranslations } from "next-intl";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import PasswordInputTypeInField from "@/refresh-components/form/PasswordInputTypeInField";
import { RequestNewVerificationEmail } from "../waiting-on-verification/RequestNewVerificationEmail";
import { User } from "@/lib/types";
import { verifyEmail } from "@/lib/auth/svc";
import {
  NEXT_PUBLIC_CLOUD_ENABLED,
  NEXT_PUBLIC_FORGOT_PASSWORD_ENABLED,
} from "@/lib/constants";

const WRONG_PASSWORD_CODE = "VERIFY_USER_WRONG_PASSWORD";

interface VerifyValues {
  password: string;
}

export interface VerifyProps {
  user: User | null;
}

export default function Verify({ user }: VerifyProps) {
  const t = useTranslations("auth");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const token = searchParams.get("token");
  const firstUser =
    searchParams.get("first_user") === "true" && NEXT_PUBLIC_CLOUD_ENABLED;

  const [error, setError] = useState(
    token ? "" : t("verifyEmail.missingToken.error")
  );
  const [wrongPassword, setWrongPassword] = useState(false);

  async function submit(
    { password }: VerifyValues,
    { setFieldError }: FormikHelpers<VerifyValues>
  ) {
    if (!token) return;
    setError("");
    setWrongPassword(false);
    try {
      await verifyEmail(token, password);
    } catch (e) {
      const detail =
        e instanceof Error && e.message
          ? e.message
          : t("verifyEmail.unknownError.text");
      if (detail === WRONG_PASSWORD_CODE) {
        setWrongPassword(true);
        setFieldError("password", t("verifyEmail.wrongPassword.error"));
      } else {
        setError(
          t("verifyEmail.verificationFailed.error", { errorDetail: detail })
        );
      }
      return;
    }
    // Redirect to login page instead of /app so user can log in
    // from any browser (not dependent on the original signup session)
    navigation.load(
      firstUser
        ? "/auth/login?verified=true&first_user=true"
        : "/auth/login?verified=true"
    );
  }

  return (
    <AuthFlowContainer>
      <div className="flex w-full flex-col gap-4">
        <div className="flex flex-col gap-1">
          <Text as="p" font="heading-headline">
            {t("verifyEmail.heading.title")}
          </Text>
          <Text as="p" font="main-ui-body" color="text-03">
            {t("verifyEmail.prompt.text")}
          </Text>
        </div>

        {token && (
          <Formik
            initialValues={{ password: "" }}
            validationSchema={Yup.object().shape({
              password: Yup.string().required(
                t("resetPassword.passwordRequired.error")
              ),
            })}
            onSubmit={submit}
          >
            {({ isSubmitting }) => (
              <Form className="flex w-full flex-col gap-4">
                <InputVertical
                  title={t("verifyEmail.passwordField.label")}
                  withLabel="password"
                >
                  <PasswordInputTypeInField
                    name="password"
                    autoComplete="current-password"
                  />
                </InputVertical>
                {wrongPassword && NEXT_PUBLIC_FORGOT_PASSWORD_ENABLED && (
                  <NavLink
                    href="/auth/forgot-password"
                    className="text-text-05 mainUiAction underline"
                  >
                    {t("verifyEmail.resetPasswordLink.label")}
                  </NavLink>
                )}
                <Button disabled={isSubmitting} type="submit" width="full">
                  {t("verifyEmail.submitButton.label")}
                </Button>
              </Form>
            )}
          </Formik>
        )}

        {error && (
          <div role="alert">
            <Text as="p">{error}</Text>
            {user && (
              <RequestNewVerificationEmail email={user.email}>
                {/* TODO(@raunakab): migrate to @opal/components Text */}
                <p className="text-sm mt-2 text-link">
                  {t("verifyEmail.getNewEmailLink.label")}
                </p>
              </RequestNewVerificationEmail>
            )}
          </div>
        )}
      </div>
    </AuthFlowContainer>
  );
}
