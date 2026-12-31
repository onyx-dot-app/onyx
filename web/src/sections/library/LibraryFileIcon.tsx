import type { IconFunctionComponent, IconProps } from "@opal/types";
import { cn } from "@opal/utils";
import { fileHeroFamily, type FileHeroFamily } from "@/lib/library/fileHero";
import { getFileIcon } from "@/lib/utils";

/** The color of each file family's icon, in a list row and on a card. */
export const FAMILY_ICON_CLASS = {
  doc: "stroke-theme-blue-05",
  sheet: "stroke-theme-green-05",
  slides: "stroke-theme-orange-05",
  pdf: "stroke-theme-red-05",
  code: "stroke-theme-purple-05",
  image: "stroke-theme-sky-05",
  other: "stroke-text-03",
} satisfies Record<FileHeroFamily, string>;

// One component per icon and color: a new one on each render would remount
// the row's icon.
const tinted = new Map<
  IconFunctionComponent,
  Map<FileHeroFamily, IconFunctionComponent>
>();

/** A file's type icon in its family's color. */
export function libraryFileIcon(
  name: string,
  mimeType: string | null
): IconFunctionComponent {
  const Icon = getFileIcon(name);
  const family = fileHeroFamily({ name, mimeType });
  const byFamily =
    tinted.get(Icon) ?? new Map<FileHeroFamily, IconFunctionComponent>();
  tinted.set(Icon, byFamily);
  const known = byFamily.get(family);
  if (known) return known;
  function TintedIcon({ className, ...props }: IconProps) {
    return (
      <Icon {...props} className={cn(className, FAMILY_ICON_CLASS[family])} />
    );
  }
  byFamily.set(family, TintedIcon);
  return TintedIcon;
}
