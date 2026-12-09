import "@opal/components/read-only-region/styles.css";
import type { ReactNode } from "react";
import { Disabled } from "@opal/core";
import { ReadableRegionContext } from "@opal/components/read-only-region/context";
import type { RichStr } from "@opal/types";

export interface ReadOnlyRegionProps {
  /**
   * When `true`, the children are shown but cannot be used: dimmed, no
   * pointer, no focus, no keyboard. When `false`, the children render as they
   * are.
   * @default true
   */
  readOnly?: boolean;

  /**
   * Why the region is read-only, shown on hover. Supports inline markdown via
   * `markdown()`. Screen readers read it from a hidden live region. Not shown
   * in a `readable` region.
   */
  tooltip?: string | RichStr;

  /**
   * Keeps the content readable: full contrast, selectable text, working links
   * and scrolling. Only the form controls are disabled, and they are dimmed.
   * @default false
   */
  readable?: boolean;

  children?: ReactNode;
}

/**
 * A region of the page the user can see but not use: a whole settings page
 * on a plan that does not include it, a form while a request is pending.
 *
 * Built on `Disabled`, which dims the region, blocks the pointer and disables
 * the form controls inside. On top of that the children are `inert`, so the
 * browser also skips elements that are focusable without being form controls
 * (cards and rows with a key handler). Nothing inside can take focus, so no
 * popup or editor can open from it. Only the children are inert, not the
 * wrapper: the reason stays in the accessibility tree and the tooltip stays
 * reachable by pointer.
 *
 * A `readable` region is for content the user still reads and copies, such
 * as a workspace that can no longer be changed: only the form controls are
 * disabled (a disabled fieldset) and dimmed; text, links, tabs and scrolling
 * work.
 *
 * @example
 * ```tsx
 * <ReadOnlyRegion readOnly={!planIncludesIt} tooltip="Available on Enterprise">
 *   <SettingsForm />
 * </ReadOnlyRegion>
 *
 * <ReadOnlyRegion readOnly={trialEnded} readable>
 *   <Page />
 * </ReadOnlyRegion>
 * ```
 */
export function ReadOnlyRegion({
  readOnly = true,
  tooltip,
  readable = false,
  children,
}: ReadOnlyRegionProps) {
  if (readable) {
    // Always rendered, so toggling `readOnly` does not remount the children.
    return (
      <fieldset
        disabled={readOnly}
        className="contents"
        data-opal-read-only-readable={readOnly || undefined}
      >
        <ReadableRegionContext.Provider value={readOnly}>
          {children}
        </ReadableRegionContext.Provider>
      </fieldset>
    );
  }
  return (
    <Disabled disabled={readOnly} tooltip={tooltip}>
      <div className="contents" inert={readOnly || undefined}>
        {children}
      </div>
    </Disabled>
  );
}
