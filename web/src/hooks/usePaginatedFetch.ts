"use client";

import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { useCallback, useMemo, useState } from "react";
import useSWR from "swr";
import type { Route } from "next";

import { errorHandlingFetcher } from "@/lib/fetcher";

// Any type that has an id property
type PaginatedType = {
  id: number | string;
  [key: string]: any;
};

interface PaginatedApiResponse<T extends PaginatedType> {
  items: T[];
  total_items: number;
}

interface PaginationConfig {
  itemsPerPage: number;
  pagesPerBatch: number;
  batchKey: (params: URLSearchParams) => string;
  query?: string;
  filter?: Record<string, string | boolean | number | string[] | Date>;
  refreshIntervalInMs?: number;
  disableUrlSync?: boolean;
}

interface PaginatedHookReturnData<T extends PaginatedType> {
  currentPageData: T[] | null;
  isLoading: boolean;
  error: Error | null;
  currentPage: number;
  totalPages: number;
  totalItems: number;
  goToPage: (page: number) => void;
  refresh: () => Promise<void>;
}

async function fetchBatch<T extends PaginatedType>(
  url: string
): Promise<PaginatedApiResponse<T>> {
  const responseData = await errorHandlingFetcher<PaginatedApiResponse<T>>(url);
  if (
    !Array.isArray(responseData.items) ||
    typeof responseData.total_items !== "number"
  ) {
    throw new Error(
      "Sorry, we encountered an issue with the data format. Please try again or contact support if the problem persists."
    );
  }
  return responseData;
}

function usePaginatedFetch<T extends PaginatedType>({
  itemsPerPage,
  pagesPerBatch,
  batchKey,
  query,
  filter,
  refreshIntervalInMs = 5000,
  disableUrlSync = false,
}: PaginationConfig): PaginatedHookReturnData<T> {
  const navigation = useNavigation();
  const currentPath = usePathname();
  const searchParams = useSearchParams();

  const [currentPage, setCurrentPage] = useState(() => {
    const page = disableUrlSync ? 1 : Number(searchParams?.get("page"));
    return Number.isSafeInteger(page) && page > 0 ? page : 1;
  });

  // The total the last loaded batch reported, kept while the next one loads.
  const [totalItems, setTotalItems] = useState(0);

  // A new path, query, filter or page size starts over at the first page.
  const resetKey = JSON.stringify({ currentPath, query, filter, itemsPerPage });
  const [pageResetKey, setPageResetKey] = useState(resetKey);
  if (pageResetKey !== resetKey) {
    setPageResetKey(resetKey);
    setCurrentPage(1);
    setTotalItems(0);
  }

  const batchNum = Math.floor((currentPage - 1) / pagesPerBatch);
  const batchPageNum = (currentPage - 1) % pagesPerBatch;

  const batchUrl = (num: number): string => {
    const params = new URLSearchParams({
      page_num: num.toString(),
      page_size: (pagesPerBatch * itemsPerPage).toString(),
    });
    if (query) params.set("q", query);
    if (filter) {
      for (const [key, value] of Object.entries(filter)) {
        if (Array.isArray(value)) {
          value.forEach((str) => params.append(key, str));
        } else {
          params.set(key, value.toString());
        }
      }
    }
    return batchKey(params);
  };

  // SWR skips the refresh while the tab is hidden.
  const {
    data: batch,
    error,
    isLoading,
    mutate,
  } = useSWR<PaginatedApiResponse<T>>(batchUrl(batchNum), fetchBatch, {
    refreshInterval: refreshIntervalInMs || 0,
  });

  if (
    pageResetKey === resetKey &&
    batch !== undefined &&
    batch.total_items !== totalItems
  ) {
    setTotalItems(batch.total_items);
  }

  // Warms the cache with the first, previous and next batches.
  const nextBatchNum = batchNum + 1;
  const hasNextBatch =
    nextBatchNum * pagesPerBatch * itemsPerPage <= totalItems;
  useSWR<PaginatedApiResponse<T>>(
    hasNextBatch ? batchUrl(nextBatchNum) : null,
    fetchBatch
  );
  useSWR<PaginatedApiResponse<T>>(
    batchUrl(Math.max(batchNum - 1, 0)),
    fetchBatch
  );
  useSWR<PaginatedApiResponse<T>>(batchUrl(0), fetchBatch);

  // Keep the last loaded page while SWR fetches the next batch.
  const [loadedPage, setLoadedPage] = useState<{
    batch: PaginatedApiResponse<T>;
    start: number;
    size: number;
  } | null>(null);
  const start = batchPageNum * itemsPerPage;
  if (
    batch !== undefined &&
    (loadedPage?.batch !== batch ||
      loadedPage.start !== start ||
      loadedPage.size !== itemsPerPage)
  ) {
    setLoadedPage({ batch, start, size: itemsPerPage });
  }
  const currentPageData = useMemo(
    () =>
      loadedPage?.batch.items.slice(
        loadedPage.start,
        loadedPage.start + loadedPage.size
      ) ?? null,
    [loadedPage]
  );

  const totalPages =
    totalItems === 0 ? 1 : Math.ceil(totalItems / itemsPerPage);

  // Updates the URL with the current page number
  const updatePageUrl = useCallback(
    (page: number) => {
      if (disableUrlSync || !currentPath || !searchParams) return;
      const params = new URLSearchParams(searchParams);
      params.set("page", page.toString());
      // SAFETY: currentPath is the current pathname, a route of this app.
      navigation.go(`${currentPath}?${params.toString()}` as Route, {
        replace: true,
        scroll: false,
      });
    },
    [disableUrlSync, currentPath, navigation, searchParams]
  );

  const goToPage = useCallback(
    (newPage: number) => {
      setCurrentPage(newPage);
      updatePageUrl(newPage);
    },
    [updatePageUrl]
  );

  const refresh = useCallback(async () => {
    await mutate();
  }, [mutate]);

  return {
    currentPage,
    currentPageData,
    totalPages,
    totalItems,
    goToPage,
    refresh,
    isLoading,
    error:
      error instanceof Error ? error : error ? new Error(String(error)) : null,
  };
}

export default usePaginatedFetch;
