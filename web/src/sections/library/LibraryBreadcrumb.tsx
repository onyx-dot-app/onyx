"use client";

import { Fragment } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgChevronRight } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { LibraryBreadcrumbItem as LibraryCrumb } from "@onyx-ai/shared/api";
import { LIBRARY_PATH, libraryFolderHref } from "@/lib/library/utils";

interface LibraryBreadcrumbProps {
  // The folders above the current one, My Library first
  trail: LibraryCrumb[];
  current: LibraryCrumb;
  // Opens a folder in place, as in the Move dialog; else each crumb is a link
  onOpen?: (folderId: string) => void;
}

/** My Library > Plans > Q3: each folder above is a link back to it. */
export function LibraryBreadcrumb({
  trail,
  current,
  onOpen,
}: LibraryBreadcrumbProps) {
  const t = useTranslations("library.breadcrumb");
  const navigation = useNavigation();
  // The root's stored name is not translated
  const label = (crumb: LibraryCrumb, index: number) =>
    index === 0 ? t("root") : crumb.name;
  return (
    // The first crumb's text lines up with the page's text, not its button
    <nav aria-label={t("label")} className="-ms-2">
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        height="auto"
        gap={0.25}
        wrap
      >
        {trail.map((crumb, index) => {
          const link = onOpen
            ? null
            : navigation.linkTo(
                index === 0 ? LIBRARY_PATH : libraryFolderHref(crumb.id),
                { scroll: false }
              );
          return (
            <Fragment key={crumb.id}>
              <Button
                prominence="tertiary"
                href={link?.href}
                onClick={(event) =>
                  link ? link.onClick(event) : onOpen?.(crumb.id)
                }
              >
                {label(crumb, index)}
              </Button>
              <SvgChevronRight size={12} className="shrink-0 stroke-text-02" />
            </Fragment>
          );
        })}
        <div className="min-w-0 px-1">
          <Text
            font="main-ui-action"
            color="text-04"
            maxLines={1}
            aria-current="page"
          >
            {label(current, trail.length)}
          </Text>
        </div>
      </Section>
    </nav>
  );
}
