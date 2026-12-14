"use client";

import "@opal/components/keycap/styles.css";
import { Fragment } from "react";
import { Text } from "@opal/components";
import { Disabled } from "@opal/core";
import { SvgChevronDown, SvgChevronUp } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";

// The arrow glyphs sit low in most fonts, so these keys show a centred caret.
// The glyph stays as the key's text for screen readers.
const KEY_ICONS: Readonly<Record<string, IconFunctionComponent>> = {
  "↑": SvgChevronUp,
  "↓": SvgChevronDown,
};

interface KeycapProps {
  /** The key, e.g. "Esc", "↵", "⌫" or "⌘". */
  children: string;
}

/** One keyboard key in a box, for a shortcut hint. */
function Keycap({ children }: KeycapProps) {
  const Icon = KEY_ICONS[children];
  return (
    <kbd className="opal-keycap">
      {Icon ? (
        <>
          <Icon size={12} aria-hidden className="opal-keycap-icon" />
          <span className="sr-only">{children}</span>
        </>
      ) : (
        <Text font="secondary-body" color="text-02">
          {children}
        </Text>
      )}
    </kbd>
  );
}

interface KeyHint {
  /** The keys to press together, each in its own `Keycap`. */
  keys: readonly string[];
  /** What the keys do, e.g. "Send Now". */
  label: string | RichStr;
  /** The keys do nothing now: the hint stays, dimmed, so the row keeps its
   *  shape. */
  disabled?: boolean;
}

interface KeyHintsProps {
  hints: readonly KeyHint[];
}

/** A row of keyboard hints, such as "[Esc] Stop · [↑] Previous": each hint's
 *  keys in keycaps, then what they do, with a dot between hints. */
function KeyHints({ hints }: KeyHintsProps) {
  return (
    <div className="opal-key-hints">
      {hints.map((hint, index) => (
        <Fragment key={hint.keys.join("+")}>
          {index > 0 && (
            <Text font="secondary-body" color="text-02">
              ·
            </Text>
          )}
          <Disabled disabled={hint.disabled ?? false}>
            <span className="opal-key-hint">
              <span className="opal-key-hint-keys">
                {hint.keys.map((key) => (
                  <Keycap key={key}>{key}</Keycap>
                ))}
              </span>
              <Text font="secondary-body" color="text-02">
                {hint.label}
              </Text>
            </span>
          </Disabled>
        </Fragment>
      ))}
    </div>
  );
}

export { Keycap, KeyHints, type KeycapProps, type KeyHint, type KeyHintsProps };
