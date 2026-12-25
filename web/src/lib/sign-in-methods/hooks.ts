import type { SignInMethodSnapshot } from "@onyx-ai/shared/api";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

interface MySignInMethods {
  methods: SignInMethodSnapshot[];
  isLoading: boolean;
  error?: unknown;
}

/** The ways that the current user signed in, oldest first. */
export function useMySignInMethods(): MySignInMethods {
  const { data, error, isLoading } = useSWR<SignInMethodSnapshot[]>(
    SWR_KEYS.userSignInMethods,
    errorHandlingFetcher
  );
  return { methods: data ?? [], isLoading, error };
}
