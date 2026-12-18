"use client";

import { useEffect, useRef, useState, type RefObject } from "react";
import type {
  IntegrationUrlInputProps,
  IntegrationUrlState,
} from "@/sections/integrations/IntegrationUrlInput";
import { normalizedUrl } from "@/sections/integrations/signIn";

/** What a probe found at a URL, or why the URL cannot be used. */
export type UrlProbeOutcome<R> = { result: R } | { error: string };

/** Checks a URL: null for a blank value. It rejects only when `signal`
 * aborts. */
export type UrlProbe<R> = (
  url: string | null,
  signal: AbortSignal
) => Promise<UrlProbeOutcome<R>>;

interface UseIntegrationUrlCheckOptions<R> {
  /** The URL that counts as checked at the start, such as the saved URL.
   * Remount the field, with a `key`, to start from another one. */
  initialUrl: string | null;
  /** The text of a field that has no checked URL yet. */
  initialValue?: string;
  probe: UrlProbe<R>;
  /** Uses a URL that passed. A returned string keeps the field in edit
   * mode with that error, such as a save that failed; "" shows no error. */
  onPassed: (
    url: string | null,
    result: R
  ) => void | string | Promise<void | string>;
  /** The error of a value that is not an http or https URL. */
  invalidError: string;
}

export interface IntegrationUrlCheck<R> {
  /** Spread on `IntegrationUrlInput`. */
  inputProps: Pick<
    IntegrationUrlInputProps,
    | "value"
    | "onChange"
    | "state"
    | "onEdit"
    | "onCheck"
    | "onCancel"
    | "onBlur"
    | "error"
  > & { ref: RefObject<HTMLInputElement | null> };
  state: IntegrationUrlState;
  error: string | null;
  /** The URL of the last check that passed: null before one passes, and
   * for a blank value that passed. */
  checkedUrl: string | null;
  /** Checks the value now, with `probe`, or with another probe for this
   * check only. Does nothing while a check runs. */
  check: (probe?: UrlProbe<R>) => Promise<void>;
}

/** Two values are the same URL when they normalize the same. */
function urlKey(value: string): string {
  return normalizedUrl(value) ?? value.trim();
}

/** The edit rules of a URL that Onyx checks before it uses it. A pencil, or
 * a click on the read-only URL, enters edit mode with the caret at the end.
 * Enter checks the value; so does blur, when the value differs from the
 * checked URL. A check that passes calls `onPassed`, and one that fails
 * keeps the typed value with its error. Escape, blur with no change, or
 * blur after a failed check returns to the checked URL. */
export function useIntegrationUrlCheck<R>({
  initialUrl,
  initialValue,
  probe,
  onPassed,
  invalidError,
}: UseIntegrationUrlCheckOptions<R>): IntegrationUrlCheck<R> {
  const ref = useRef<HTMLInputElement>(null);
  const [value, setValue] = useState(initialUrl ?? initialValue ?? "");
  // The text that the last check passed; null before one passes.
  const [checkedText, setCheckedText] = useState<string | null>(initialUrl);
  const [editing, setEditing] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The check in flight. Leaving the page drops it.
  const run = useRef<AbortController | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- aborts the URL check request in flight on unmount
  useEffect(
    () => () => {
      run.current?.abort();
      run.current = null;
    },
    []
  );

  const changed = checkedText !== null && urlKey(value) !== urlKey(checkedText);
  const state: IntegrationUrlState = checking
    ? "checking"
    : checkedText === null
      ? "editing"
      : !editing
        ? "checked"
        : changed
          ? "changed"
          : "editing";

  async function check(runProbe: UrlProbe<R> = probe) {
    if (run.current) return;
    const text = value;
    const url = text.trim() ? normalizedUrl(text) : null;
    if (text.trim() && !url) {
      setEditing(true);
      setError(invalidError);
      return;
    }
    const controller = new AbortController();
    run.current = controller;
    setChecking(true);
    setError(null);
    const outcome = await runProbe(url, controller.signal).catch(() => null);
    if (controller.signal.aborted) return;
    const refusal =
      outcome === null
        ? ""
        : "error" in outcome
          ? outcome.error
          : await onPassed(url, outcome.result);
    if (controller.signal.aborted) return;
    run.current = null;
    setChecking(false);
    if (typeof refusal === "string") {
      setEditing(true);
      setError(refusal || null);
      return;
    }
    // The field shows the URL as Onyx checked it.
    const passed = url ?? text;
    setValue(passed);
    setCheckedText(passed);
    setEditing(false);
  }

  function exit() {
    if (checkedText === null) return;
    setValue(checkedText);
    setEditing(false);
    setError(null);
  }

  return {
    inputProps: {
      ref,
      value,
      onChange: (next) => {
        setValue(next);
        setError(null);
      },
      state,
      onEdit: () => {
        setEditing(true);
        const input = ref.current;
        if (!input) return;
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
      },
      onCheck: () => void check(),
      onCancel: () => {
        if (!run.current) exit();
      },
      onBlur: () => {
        if (run.current || checkedText === null || !editing) return;
        if (changed && error === null) void check();
        else exit();
      },
      error: error ?? undefined,
    },
    state,
    error,
    checkedUrl: checkedText === null ? null : normalizedUrl(checkedText),
    check,
  };
}
