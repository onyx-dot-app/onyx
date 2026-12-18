"use client";

import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { useCallback, useEffect, useState, useRef, useMemo } from "react";
import type { Route } from "next";

import { errorHandlingFetcher } from "@/lib/fetcher";
import { useVisibilityGatedInterval } from "@/hooks/useVisibilityGatedInterval";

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
  endpoint: string;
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

function usePaginatedFetch<T extends PaginatedType>({
  itemsPerPage,
  pagesPerBatch,
  endpoint,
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
  const [currentPageData, setCurrentPageData] = useState<T[] | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [totalItems, setTotalItems] = useState<number>(0);
  const [cachedBatches, setCachedBatches] = useState<{ [key: number]: T[][] }>(
    {}
  );

  // Tracks ongoing requests to avoid duplicate requests, uses ref to persist across renders
  const requestKey = useMemo(
    () =>
      JSON.stringify({ endpoint, query, filter, itemsPerPage, pagesPerBatch }),
    [endpoint, query, filter, itemsPerPage, pagesPerBatch]
  );
  const cacheScope = useMemo(
    () => JSON.stringify({ currentPath, query, filter, itemsPerPage }),
    [currentPath, query, filter, itemsPerPage]
  );
  const cacheScopeRef = useRef(cacheScope);
  const requestKeyRef = useRef(requestKey);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the committed request key for async batch responses
  useEffect(() => {
    requestKeyRef.current = requestKey;
  }, [requestKey]);
  const ongoingRequestsRef = useRef<Set<string>>(new Set());

  const totalPages = useMemo(() => {
    if (totalItems === 0) return 1;
    return Math.ceil(totalItems / itemsPerPage);
  }, [totalItems, itemsPerPage]);

  const batchAndPageIndices = useMemo(() => {
    const batchNum = Math.floor((currentPage - 1) / pagesPerBatch);
    const batchPageNum = (currentPage - 1) % pagesPerBatch;
    return { batchNum, batchPageNum };
  }, [currentPage, pagesPerBatch]);

  const currentBatchRef = useRef(batchAndPageIndices.batchNum);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the committed batch number for async fetch errors
  useEffect(() => {
    currentBatchRef.current = batchAndPageIndices.batchNum;
  }, [batchAndPageIndices]);

  // Fetches a batch of data and stores it in the cache
  const fetchBatchData = useCallback(
    async (batchNum: number) => {
      const requestId = `${requestKey}:${batchNum}`;
      // Prevents duplicate requests
      if (ongoingRequestsRef.current.has(requestId)) {
        return;
      }
      ongoingRequestsRef.current.add(requestId);

      try {
        const params = new URLSearchParams({
          page_num: batchNum.toString(),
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

        const url = `${endpoint}?${params.toString()}`;
        const responseData =
          await errorHandlingFetcher<PaginatedApiResponse<T>>(url);

        if (requestKeyRef.current !== requestKey) {
          return;
        }

        if (
          !Array.isArray(responseData.items) ||
          typeof responseData.total_items !== "number"
        ) {
          throw new Error(
            "Sorry, we encountered an issue with the data format. Please try again or contact support if the problem persists."
          );
        }

        if (batchNum === currentBatchRef.current) setError(null);
        setTotalItems(responseData.total_items);

        const pagesInBatch = Array.from({ length: pagesPerBatch }, (_, i) => {
          const startIndex = i * itemsPerPage;
          return responseData.items.slice(
            startIndex,
            startIndex + itemsPerPage
          );
        });

        setCachedBatches((prev) => ({
          ...prev,
          [batchNum]: pagesInBatch,
        }));
      } catch (error) {
        console.error("Paginated fetch failed", { endpoint, batchNum, error });
        if (
          requestKeyRef.current !== requestKey ||
          batchNum !== currentBatchRef.current
        ) {
          return;
        }
        setError(error instanceof Error ? error : new Error(String(error)));
        // no batch will land in the cache now, and that is the only other place
        // isLoading is cleared — without this a denied fetch spins forever
        setIsLoading(false);
      } finally {
        ongoingRequestsRef.current.delete(requestId);
      }
    },
    [endpoint, pagesPerBatch, itemsPerPage, query, filter, requestKey]
  );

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

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- fetches the current and nearby batches from the server
  useEffect(() => {
    const { batchNum } = batchAndPageIndices;
    const nextBatchNum = batchNum + 1;
    const prevBatchNum = Math.max(batchNum - 1, 0);

    if (!cachedBatches[batchNum]) {
      setIsLoading(true);
      fetchBatchData(batchNum);
    }

    const totalItemsIncludingNextBatch =
      nextBatchNum * pagesPerBatch * itemsPerPage;
    if (
      totalItemsIncludingNextBatch <= totalItems &&
      !cachedBatches[nextBatchNum]
    ) {
      fetchBatchData(nextBatchNum);
    }

    if (!cachedBatches[prevBatchNum]) {
      fetchBatchData(prevBatchNum);
    }

    // Ensure first batch is always loaded
    if (!cachedBatches[0]) {
      fetchBatchData(0);
    }
  }, [currentPage, cachedBatches, totalPages, pagesPerBatch, fetchBatchData]);

  // Updates current page data from the cache
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- shows the current page from the fetched batch cache
  useEffect(() => {
    const { batchNum, batchPageNum } = batchAndPageIndices;

    const cachedBatch = cachedBatches[batchNum];
    if (cachedBatch !== undefined) {
      const cachedBatchPage = cachedBatch[batchPageNum];
      if (cachedBatchPage !== undefined) {
        setCurrentPageData(cachedBatchPage);
        setIsLoading(false);
      }
    }
  }, [currentPage, cachedBatches, pagesPerBatch]);

  // Periodic refresh; visibility-gated so backgrounded admin tabs stop polling
  useVisibilityGatedInterval(() => {
    const { batchNum } = batchAndPageIndices;
    fetchBatchData(batchNum);
  }, refreshIntervalInMs || null);

  const refresh = useCallback(async () => {
    const { batchNum } = batchAndPageIndices;
    await fetchBatchData(batchNum);
  }, [currentPage, pagesPerBatch, fetchBatchData]);

  // Cache invalidation
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the batch cache when the route or fetch inputs change
  useEffect(() => {
    if (cacheScopeRef.current === cacheScope) return;
    cacheScopeRef.current = cacheScope;
    setCachedBatches({});
    setTotalItems(0);
    setCurrentPage(1);
    setError(null);
  }, [cacheScope]);

  return {
    currentPage,
    currentPageData,
    totalPages,
    totalItems,
    goToPage,
    refresh,
    isLoading,
    error,
  };
}

export default usePaginatedFetch;
