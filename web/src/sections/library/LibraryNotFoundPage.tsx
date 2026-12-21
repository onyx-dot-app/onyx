"use client";

import { useTranslations } from "next-intl";
import SvgNotFound from "@opal/illustrations/not-found";
import { usePageDocumentTitle } from "@/lib/app/hooks";
import { MissingState } from "@/lib/common/components";
import { LIBRARY_MY_FILES_PATH } from "@/lib/library/paths";

/** A Library path with no page: says so in the Library, with My files. */
export default function LibraryNotFoundPage() {
  const t = useTranslations("library.notFound");
  usePageDocumentTitle(t("title"));
  return (
    <MissingState
      illustration={SvgNotFound}
      title={t("title")}
      description={t("description")}
      action={{ label: t("openMyFiles"), href: LIBRARY_MY_FILES_PATH }}
      testId="library-not-found"
    />
  );
}
