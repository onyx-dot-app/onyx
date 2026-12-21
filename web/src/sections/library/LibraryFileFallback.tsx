"use client";

import { createContext, useContext } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { SvgSparkle } from "@opal/icons";
import type { AppLinkProps } from "@/lib/navigation/hooks";

/** The Ask Onyx link of the file: a new chat with the file attached. */
export const AskOnyxLink = createContext<AppLinkProps>({
  href: "/app",
  onClick: () => {},
});

/** Ask Onyx about the file, on the card of a file that does not show. */
export function AskOnyxButton() {
  const t = useTranslations("library.file");
  const askOnyxLink = useContext(AskOnyxLink);
  return (
    <Button prominence="secondary" size="lg" icon={SvgSparkle} {...askOnyxLink}>
      {t("askOnyx")}
    </Button>
  );
}
