"use client";

import { MessageCard } from "@opal/components";
import { markdown } from "@opal/utils";
import { useTranslations } from "next-intl";
import { CONTACT_SALES_URL } from "@/lib/constants";

/** Cloud's sign-up page, opened without a sign-up link: who can still sign up. */
export default function SignupCodeNotice() {
  const t = useTranslations("auth");
  return (
    <MessageCard
      variant="info"
      title={t("signup.signupCodeNotice.title")}
      description={markdown(
        t("signup.signupCodeNotice.description", {
          salesUrl: CONTACT_SALES_URL,
        })
      )}
    />
  );
}
