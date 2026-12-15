"use client";

import React from "react";
import { cn, clickOnKeyDown } from "@opal/utils";
import { Text } from "@opal/components";
import { SvgX } from "@opal/icons";
import type { IconProps } from "@opal/types";

const variantStyles = {
  display: {
    container: "flex items-center p-1",
    icon: "size-4 stroke-text-03",
    text: { font: "secondary-body", color: "text-03" },
  },
  editable: {
    container: "flex items-center gap-1 px-2 py-1",
    icon: "size-3 stroke-text-03",
    text: { font: "main-ui-body", color: "text-04" },
  },
} as const;

export interface TagProps {
  label: string;
  variant?: "display" | "editable";
  icon?: React.FunctionComponent<IconProps>;
  onRemove?: () => void;
  /** Gets the mouse event on a click; none from the keyboard. */
  onClick?: (event?: React.MouseEvent<HTMLDivElement>) => void;
  className?: string;
  ref?: React.Ref<HTMLDivElement>;
}

export default function Tag({
  label,
  variant = "display",
  icon: Icon,
  onRemove,
  onClick,
  className,
  ref,
}: TagProps) {
  const styles = variantStyles[variant];

  const tagClassName = cn(
    styles.container,
    "rounded-08",
    "bg-background-tint-02 hover:bg-background-tint-03",
    "focus-visible:shadow-[0_0_0_2px_var(--background-tint-04)]",
    "outline-hidden transition-colors",
    onClick || variant === "display" ? "cursor-pointer" : undefined,
    className
  );

  const body = (
    <>
      {Icon && <Icon className={styles.icon} />}
      <Text {...styles.text}>{label}</Text>
      {onRemove && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onRemove();
          }}
          className="p-0.5 stroke-text-02 hover:stroke-text-03"
          aria-label={`Remove ${label} filter`}
        >
          <SvgX className="size-3" />
        </button>
      )}
    </>
  );

  if (!onClick) {
    return (
      <div ref={ref} className={tagClassName}>
        {body}
      </div>
    );
  }

  return (
    // The tag can hold its own remove button, so it stays a div with button
    // semantics rather than a <button> wrapping a <button>.
    <div
      ref={ref}
      className={tagClassName}
      role="button"
      tabIndex={0}
      onClick={onClick}
      onKeyDown={clickOnKeyDown(onClick)}
    >
      {body}
    </div>
  );
}
