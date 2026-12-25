import { useLayoutEffect, type RefObject } from "react";

/**
 * Tells React about the values that the browser put in the server's fields,
 * such as a saved login. React keeps such a value in the field at hydration,
 * but fires no change event for it, so the form would not have it. Call it in
 * the page that holds the form: a part of the document hydrates as one, and
 * the parts above it hydrate first.
 */
export function useEarlyValues(rootRef: RefObject<HTMLElement | null>) {
  useLayoutEffect(() => {
    const inputs = [...(rootRef.current?.querySelectorAll("input") ?? [])];
    // Hydration sets `defaultValue` to the value that React rendered.
    const early = inputs
      .filter((input) => input.value !== input.defaultValue)
      .map((input) => ({ input, value: input.value }));
    // After this commit, so the form renders between two fields: Formik
    // validates a change against the values of its last render.
    queueMicrotask(() => {
      for (const { input, value } of early) {
        // React drops an event for a value that it knows, and it does not see
        // a value that the native setter writes.
        input.value = "";
        Object.getOwnPropertyDescriptor(
          HTMLInputElement.prototype,
          "value"
        )?.set?.call(input, value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
  }, [rootRef]);
}
