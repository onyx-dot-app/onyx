/**
 * The entry point for Opal's hooks.
 *
 * Each is declared as a default export in its own file; this names them so
 * callers outside Opal import from `@opal/hooks` rather than reaching for the
 * file. Opal's own files keep importing each other directly — a sibling
 * reaching back through the barrel is a cycle.
 *
 * `createSharedHook` is a factory rather than a hook, but its subject is hooks
 * and this is where a caller looks for it.
 */

export { default as createSharedHook } from "@opal/hooks/createSharedHook";
export { default as useContainerCenter } from "@opal/hooks/useContainerCenter";
export {
  default as useContextMenuAnchor,
  type UseContextMenuAnchorReturn,
} from "@opal/hooks/useContextMenuAnchor";
export { default as useDeadline } from "@opal/hooks/useDeadline";
export { default as useDebouncedValue } from "@opal/hooks/useDebouncedValue";
export {
  default as useFilePicker,
  type FileDragState,
  type UseFilePickerOptions,
  type UseFilePickerReturn,
} from "@opal/hooks/useFilePicker";
export { default as useFocusOnMount } from "@opal/hooks/useFocusOnMount";
export { default as useHeldValue } from "@opal/hooks/useHeldValue";
export { default as useHoverPopover } from "@opal/hooks/useHoverPopover";
export {
  default as usePendingAction,
  type PendingAction,
} from "@opal/hooks/usePendingAction";
export {
  default as useLatestAction,
  type LatestAction,
} from "@opal/hooks/useLatestAction";
export {
  default as useGridNavigation,
  type GridDirection,
  type UseGridNavigationOptions,
  type UseGridNavigationReturn,
} from "@opal/hooks/useGridNavigation";
export {
  default as useHotkey,
  isTypingTarget,
  type UseHotkeyOptions,
} from "@opal/hooks/useHotkey";
export {
  default as useSearchableGrid,
  type UseSearchableGridOptions,
  type UseSearchableGridReturn,
} from "@opal/hooks/useSearchableGrid";
export { default as useNowMinute } from "@opal/hooks/useNowMinute";
export { default as useElementWidth } from "@opal/hooks/useElementWidth";
export { default as useOnMount } from "@opal/hooks/useOnMount";
export { default as useOverflow } from "@opal/hooks/useOverflow";
export {
  default as useRovingTabKeys,
  type UseRovingTabKeysOptions,
  type UseRovingTabKeysReturn,
} from "@opal/hooks/useRovingTabKeys";
export {
  default as useScrollEdges,
  scrollEdgeFadeClass,
} from "@opal/hooks/useScrollEdges";
export {
  default as useScreenSize,
  type ScreenSize,
} from "@opal/hooks/useScreenSize";
export { useClickOutside } from "@opal/hooks/useClickOutside";
export {
  useImageDropzone,
  type UseImageDropzoneOptions,
  type UseImageDropzoneReturn,
} from "@opal/hooks/useImageDropzone";
export { default as usePresence } from "@opal/hooks/usePresence";
export { default as usePublishedHeight } from "@opal/hooks/usePublishedHeight";
export { default as useWindowFileDrag } from "@opal/hooks/useWindowFileDrag";
