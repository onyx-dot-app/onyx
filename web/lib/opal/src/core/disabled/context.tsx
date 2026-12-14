import React from "react";

// True inside a disabled `Disabled`: that region already dims everything in
// it, so nothing inside dims again.
const AncestorDimsContext = React.createContext(false);

/**
 * Whether an enclosing `Disabled` already dims this element. A component
 * that draws its own disabled look keeps its disabled behaviour but skips
 * the look when this is true, so stacked disabled layers dim once, not
 * 0.5^n.
 */
function useAncestorDims(): boolean {
  return React.useContext(AncestorDimsContext);
}

interface AncestorDimsBoundaryProps {
  children?: React.ReactNode;
}

/**
 * Ends an enclosing `Disabled`'s dimming, and a readable read-only region, at
 * a portal. React context crosses portals but the wrapper's opacity does not,
 * so portaled content (modals, popovers, dropdowns, tooltips) draws its own
 * disabled looks again.
 */
function AncestorDimsBoundary({ children }: AncestorDimsBoundaryProps) {
  return (
    <AncestorDimsContext.Provider value={false}>
      <ReadOnlyRegionContext.Provider value={false}>
        {children}
      </ReadOnlyRegionContext.Provider>
    </AncestorDimsContext.Provider>
  );
}

// True inside a readable `ReadOnlyRegion` that is read-only.
const ReadOnlyRegionContext = React.createContext(false);

/**
 * Whether a readable read-only region around this input field turns it off. A
 * field that only helps reading, such as a search field, passes `readingAid`
 * and stays on.
 */
function useReadOnlyRegionDisables(readingAid: boolean | undefined): boolean {
  return React.useContext(ReadOnlyRegionContext) && !readingAid;
}

export {
  AncestorDimsContext,
  AncestorDimsBoundary,
  ReadOnlyRegionContext,
  useAncestorDims,
  useReadOnlyRegionDisables,
};
