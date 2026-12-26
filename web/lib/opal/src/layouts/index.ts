/* Content */
export {
  Content,
  ContentIndent,
  type ContentProps,
  type ContentIndentProps,
  type ContentOrientation,
  type ContentBadge,
  type ContentBadges,
  type ContentEditHandle,
} from "@opal/layouts/content/components";

/* ReverseContent */
export {
  ReverseContent,
  type ReverseContentProps,
} from "@opal/layouts/reverse-content/components";

/* ContentAction */
export {
  ContentAction,
  type ContentActionProps,
} from "@opal/layouts/content-action/components";

/* Toolbar */
export { Toolbar, type ToolbarProps } from "@opal/layouts/toolbar/components";

/* SplitCard */
export {
  SplitCard,
  type SplitCardProps,
} from "@opal/layouts/split-card/components";

/* Card */
export { Card, type CardHeaderProps } from "@opal/layouts/cards/components";

/* Input */
export {
  Label,
  type LabelProps,
  Vertical as InputVertical,
  type VerticalProps as InputVerticalProps,
  Horizontal as InputHorizontal,
  type HorizontalProps as InputHorizontalProps,
  InputErrorText,
  type InputErrorTextProps,
  type InputErrorType,
  InputDivider,
  InputPadder,
  type InputPadderProps,
  InputColumns,
  type InputColumnsProps,
} from "@opal/layouts/inputs/components";

/* StickyBox */
export {
  StickyBox,
  type StickyBoxItemHandle,
  type StickyBoxItemProps,
  type StickyBoxRootProps,
  type StickyEdge,
} from "@opal/layouts/sticky-box/components";

/* IllustrationContent */
export {
  IllustrationContent,
  type IllustrationContentProps,
} from "@opal/layouts/illustration-content/components";

/* CardGrid */
export {
  CardGrid,
  type CardGridProps,
} from "@opal/layouts/card-grid/components";

/* Section (general layout primitive) */
export {
  Section,
  widthClassmap,
  heightClassmap,
  type SectionProps,
  type FlexDirection,
  type JustifyContent,
  type AlignItems,
  type Length,
} from "@opal/layouts/general/components";

/* SettingsLayouts */
export * as SettingsLayouts from "@opal/layouts/settings/components";
export type {
  SettingsHeaderProps,
  SettingsLoadingProps,
  SettingsHeaderBack,
  SettingsTrailItem,
} from "@opal/layouts/settings/components";

/* RootLayout */
export * as RootLayout from "@opal/layouts/root/components";
export {
  useSidebarState,
  SidebarStateProvider,
  RootLayoutRightPanelSlotContext,
} from "@opal/layouts/root/components";
export type {
  SidebarStateProviderProps,
  RightPanelSlotSetter,
} from "@opal/layouts/root/components";

/* SidebarLayouts */
export * as SidebarLayouts from "@opal/layouts/sidebar/components";
export {
  type SidebarRootProps,
  type SidebarRailProps,
} from "@opal/layouts/sidebar/components";
export { useSidebarFolded } from "@opal/layouts/sidebar/context";

/* AuthLayouts */
export * as AuthLayouts from "@opal/layouts/auth/components";
export type {
  CardProps as AuthCardProps,
  FieldsProps as AuthFieldsProps,
  OrSeparatorProps as AuthOrSeparatorProps,
  SubmitProps as AuthSubmitProps,
} from "@opal/layouts/auth/components";

/* TagList */
export { TagList, type TagListProps } from "@opal/layouts/tag-list/components";

/* States: a body that failed to load */
export {
  ErrorState,
  type ErrorStateProps,
} from "@opal/layouts/states/components";

/* KeyValue */
export {
  KeyValue,
  type KeyValueProps,
} from "@opal/layouts/key-value/components";

/* Toast */
export {
  ToastProvider,
  type ToastProviderProps,
} from "@opal/layouts/toast/components";
export {
  toast,
  useErrorToast,
  useToast,
  useToastFromQuery,
  MAX_VISIBLE_TOASTS,
  type Toast,
  type ToastAction,
  type ToastLevel,
  type ToastOptions,
  type UseErrorToastOptions,
} from "@opal/layouts/toast/store";

/* ConfirmationModalLayout */
export {
  ConfirmationModalLayout,
  type ConfirmationModalProps,
} from "@opal/layouts/modal/components";

/* PageCenter */
export {
  PageCenter,
  type PageCenterProps,
} from "@opal/layouts/page-center/components";
