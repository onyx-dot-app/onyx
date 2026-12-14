"use client";

import { useEffect, useRef, useState } from "react";
import {
  Button,
  type ButtonProps,
} from "@opal/components/buttons/button/components";
import { copyText } from "@opal/utils";
import { SvgAlertTriangle, SvgCheck, SvgCopy } from "@opal/icons";
import { useOpalStrings } from "@opal/strings";
import type { IconFunctionComponent } from "@opal/types";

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
  /** The icon at rest, when the copy is of one known thing, such as a share
   *  link. The copied and error icons stay. */
  idleIcon?: IconFunctionComponent;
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
 * The icon is `SvgCopy` or `idleIcon` (idle), `SvgCheck` (copied), or
 * `SvgAlertTriangle` (error).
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
  idleIcon = SvgCopy,
  prominence = "tertiary",
  ...buttonProps
}: CopyButtonProps) {
  const [copyState, setCopyState] = useState<CopyState>("idle");
  const copyTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const strings = useOpalStrings();

  async function handleCopy() {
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
        return idleIcon;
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
