"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text, type DropdownMenuItem } from "@opal/components";
import { ErrorState, Section } from "@opal/layouts";
import { SvgSparkle } from "@opal/icons";
import { NoResults } from "@/lib/common/components";
import { LIBRARY_PAGE_SIZE } from "@/lib/library/constants";
import { useLibrarySearch } from "@/lib/library/hooks";
import type { LibraryChild } from "@/lib/library/types";
import { useNewSessionLink } from "@/lib/sidebar/hooks";
import LibraryTable from "@/sections/library/LibraryTable";

interface LibrarySearchResultsProps {
  term: string;
  myRootId: string | null;
  onOpen: (row: LibraryChild) => void;
  rowActions: (row: LibraryChild) => DropdownMenuItem[];
  onAskOnyx: (row: LibraryChild) => void;
}

/**
 * The files and folders of the whole Library whose name matches `term`. Give
 * it `term` as its `key`, so a new term starts at its first page.
 */
export default function LibrarySearchResults({
  term,
  myRootId,
  onOpen,
  rowActions,
  onAskOnyx,
}: LibrarySearchResultsProps) {
  const t = useTranslations("library.home");
  const tViews = useTranslations("library.views");
  const newSessionLink = useNewSessionLink();
  const [page, setPage] = useState(0);
  const search = useLibrarySearch(term, { page, pageSize: LIBRARY_PAGE_SIZE });
  const label = t("resultsFor", { query: term });
  return (
    <Section height="auto" alignItems="stretch" gap={2}>
      <Text
        as="h2"
        font="main-ui-action"
        color="text-03"
        data-testid="library-results-heading"
      >
        {label}
      </Text>
      <LibraryTable
        label={label}
        items={search.data?.items ?? []}
        totalItems={search.data?.total_items ?? 0}
        isLoading={search.isLoading}
        onPageChange={setPage}
        onOpen={onOpen}
        rowActions={rowActions}
        onAskOnyx={onAskOnyx}
        myRootId={myRootId}
        showFolder
        phoneLayout="modified"
        emptyState={
          search.error ? (
            <ErrorState title={tViews("loadError")} />
          ) : (
            <NoResults
              title={t("noResultsTitle")}
              description={t("noResultsDescription")}
              fillPage={false}
              action={
                <Button
                  prominence="secondary"
                  icon={SvgSparkle}
                  {...newSessionLink(t("askOnyxSearchPrompt", { query: term }))}
                >
                  {t("askOnyxSearch")}
                </Button>
              }
            />
          )
        }
      />
    </Section>
  );
}
