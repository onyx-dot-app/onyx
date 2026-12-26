"use client";

import { useEffect, useRef, useState } from "react";
import {
  Button,
  type ButtonProps,
} from "@opal/components/buttons/button/components";
import { copyText } from "@opal/utils";
import { SvgAlertTriangle, SvgCheck, SvgCopy } from "@opal/icons";
import { useOpalStrings } from "@opal/strings";

type CopyState = "idle" | "copied" | "error";

/** Omit that distributes over unions, preserving discriminated-union branches. */
type DistributiveOmit<T, K extends PropertyKey> = T extends unknown
  ? Omit<T, K>
  : never;

export type CopyButtonProps = DistributiveOmit<
  ButtonProps,
  "icon" | "onClick" | "rightIcon" | "children"
> & {
  /** Optional label. When provided, renders a text button. When omitted, renders icon-only. */
  children?: string;
} & (
    | {
        getCopyText: () => string;
        getHtmlContent?: () => string;
        getCopyContent?: never;
      }
    | {
        getCopyContent: () => { text: string; html: string };
        getCopyText?: never;
        getHtmlContent?: never;
      }
  );

/**
 * Button that copies text to the clipboard on click.
 *
 * The icon is always `SvgCopy` (idle), `SvgCheck` (copied), or
 * `SvgAlertTriangle` (error) — callers cannot override it.
 *
 * When `children` is provided, the button renders with a text label.
 * When omitted, it renders as an icon-only button with a default "Copy"
 * tooltip (labeled buttons get no tooltip unless one is passed explicitly).
 */
export function CopyButton({
  getCopyText,
  getHtmlContent,
  getCopyContent,
  tooltip,
  children,
  prominence = "tertiary",
  ...buttonProps
}: CopyButtonProps) {
  const [copyState, setCopyState] = useState<CopyState>("idle");
  const copyTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const strings = useOpalStrings();

  async function handleCopy(event: React.MouseEvent) {
    // A copy button inside a clickable card or row copies; it does not also
    // do what a click on its container does.
    event.stopPropagation();
    try {
      const { text, html } = getCopyContent
        ? getCopyContent()
        : { text: getCopyText(), html: getHtmlContent?.() };
      await copyText(text, html);
      setCopyState("copied");
    } catch (err) {
      console.error("Failed to copy:", err);
      setCopyState("error");
    }

    if (copyTimeoutRef.current) clearTimeout(copyTimeoutRef.current);
    copyTimeoutRef.current = setTimeout(() => {
      setCopyState("idle");
    }, 3000);
  }

  useEffect(() => {
    return () => {
      if (copyTimeoutRef.current) {
        clearTimeout(copyTimeoutRef.current);
      }
    };
  }, []);

  function getIcon() {
    switch (copyState) {
      case "copied":
        return SvgCheck;
      case "error":
        return SvgAlertTriangle;
      default:
        return SvgCopy;
    }
  }

  const resolvedProps = {
    prominence,
    "aria-label":
      children === undefined
        ? typeof tooltip === "string"
          ? tooltip
          : strings.copy
        : undefined,
    ...buttonProps,
    children,
    icon: getIcon(),
    onClick: handleCopy,
    // A labeled button already says what it does, so only icon-only buttons
    // get the default tooltip.
    tooltip: tooltip ?? (children === undefined ? strings.copy : undefined),
  } as ButtonProps;

  return <Button {...resolvedProps} />;
}
