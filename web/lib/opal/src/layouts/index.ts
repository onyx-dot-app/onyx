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

export {
  ReverseContent,
  type ReverseContentProps,
} from "@opal/layouts/reverse-content/components";

export {
  ContentAction,
  type ContentActionProps,
} from "@opal/layouts/content-action/components";

export { Toolbar, type ToolbarProps } from "@opal/layouts/toolbar/components";

export {
  SplitCard,
  type SplitCardProps,
} from "@opal/layouts/split-card/components";

export { Card, type CardHeaderProps } from "@opal/layouts/cards/components";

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
} from "@opal/layouts/inputs/components";

export {
  StickyBox,
  type StickyBoxItemHandle,
  type StickyBoxItemProps,
  type StickyBoxRootProps,
  type StickyEdge,
} from "@opal/layouts/sticky-box/components";

export {
  IllustrationContent,
  type IllustrationContentProps,
} from "@opal/layouts/illustration-content/components";

export {
  CardGrid,
  type CardGridProps,
} from "@opal/layouts/card-grid/components";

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

export * as SettingsLayouts from "@opal/layouts/settings/components";
export type {
  SettingsHeaderProps,
  SettingsLoadingProps,
} from "@opal/layouts/settings/components";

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

export * as SidebarLayouts from "@opal/layouts/sidebar/components";
export {
  type SidebarRootProps,
  type SidebarRailProps,
} from "@opal/layouts/sidebar/components";
export { useSidebarFolded } from "@opal/layouts/sidebar/context";

export * as AuthLayouts from "@opal/layouts/auth/components";
export type {
  CardProps as AuthCardProps,
  FieldsProps as AuthFieldsProps,
  OrSeparatorProps as AuthOrSeparatorProps,
  SubmitProps as AuthSubmitProps,
} from "@opal/layouts/auth/components";

export { TagList, type TagListProps } from "@opal/layouts/tag-list/components";

export {
  ErrorState,
  type ErrorStateProps,
} from "@opal/layouts/states/components";

export {
  KeyValue,
  type KeyValueProps,
} from "@opal/layouts/key-value/components";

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

export {
  ConfirmationModalLayout,
  type ConfirmationModalProps,
} from "@opal/layouts/modal/components";

export {
  PageCenter,
  type PageCenterProps,
} from "@opal/layouts/page-center/components";
