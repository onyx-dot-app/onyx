import type { IconFunctionComponent } from "@opal/types";
import {
  SvgImage,
  SvgSpreadsheetFile,
  SvgAudioFile,
  SvgVideoFile,
  SvgPowerpointFile,
  SvgCodeFile,
  SvgFileText,
  SvgBrowserFile,
} from "@opal/icons";
import { ALLOWED_URL_PROTOCOLS } from "@/lib/constants";
import { DEFAULT_LOCALE } from "@/i18n/config";

export const URI_SCHEME_REGEX = /^[a-zA-Z][a-zA-Z\d+.-]*:/;
const BARE_EMAIL_REGEX = /^[^\s@/]+@[^\s@/:]+\.[^\s@/:]+$/;

export const INTERACTIVE_SELECTOR =
  "a, button, input, textarea, select, label, [role='button'], [tabindex]:not([tabindex='-1']), [contenteditable]:not([contenteditable='false'])";

export const truncateString = (str: string, maxLength: number) => {
  return str.length > maxLength ? str.slice(0, maxLength - 1) + "..." : str;
};

/**
 * Ensures an href has a protocol, adding https:// only to bare domains.
 * Converts bare email addresses to mailto: links.
 * Preserves existing protocols, relative paths, and anchors.
 */
// A host before any path: a name with a dot, or localhost, with an optional port.
const BARE_HOST_REGEX =
  /^(localhost|[^/?#\s:@]+\.[^/?#\s:@]+)(:\d+)?([/?#]|$)/i;

/** A relative path such as `outputs/report.pdf`: no scheme, host or leading `/`. */
export function isBareRelativeHref(href: string): boolean {
  return (
    !URI_SCHEME_REGEX.test(href) &&
    !href.startsWith("/") &&
    !href.startsWith("#") &&
    !href.startsWith("?") &&
    !BARE_EMAIL_REGEX.test(href) &&
    !BARE_HOST_REGEX.test(href)
  );
}

export function ensureHrefProtocol(
  href: string | undefined
): string | undefined {
  if (!href) return href;
  const trimmedHref = href.trim();
  if (!trimmedHref) return href;

  const needsProtocol =
    !URI_SCHEME_REGEX.test(trimmedHref) &&
    !trimmedHref.startsWith("/") &&
    !trimmedHref.startsWith("#");
  if (!needsProtocol) {
    return trimmedHref;
  }

  if (BARE_EMAIL_REGEX.test(trimmedHref)) {
    return `mailto:${trimmedHref}`;
  }

  return `https://${trimmedHref}`;
}

/**
 * Custom URL transformer function for ReactMarkdown.
 * Only allows a small, safe set of protocols and strips everything else.
 * Bare email addresses are normalized to mailto: links.
 * Returning null removes the href attribute entirely.
 */
export function transformLinkUri(href: string): string | null {
  if (!href) return null;

  const trimmedHref = href.trim();
  if (!trimmedHref) return null;

  try {
    const parsedUrl = new URL(trimmedHref);
    const protocol = parsedUrl.protocol.toLowerCase();

    if (ALLOWED_URL_PROTOCOLS.some((allowed) => allowed === protocol)) {
      return trimmedHref;
    }

    return null;
  } catch {
    if (BARE_EMAIL_REGEX.test(trimmedHref)) {
      return `mailto:${trimmedHref}`;
    }

    // Allow relative URLs, but drop anything that looks like a protocol-prefixed link
    if (URI_SCHEME_REGEX.test(trimmedHref)) {
      return null;
    }

    return trimmedHref;
  }
}

/** The one value that every item has, or undefined when they differ. */
export function sharedValue<T>(values: readonly T[]): T | undefined {
  return values.every((value) => value === values[0]) ? values[0] : undefined;
}

export function isSubset(parent: string[], child: string[]): boolean {
  const parentSet = new Set(parent);
  return Array.from(new Set(child)).every((item) => parentSet.has(item));
}

export function trinaryLogic<T>(
  a: boolean | undefined,
  b: boolean,
  ifTrue: T,
  ifFalse: T
): T {
  const condition = a !== undefined ? a : b;
  return condition ? ifTrue : ifFalse;
}

// A convenience function to prevent propagation of click events to items higher up in the DOM tree.
//
// # Note:
// This is a desired behaviour in MANY locations, since we have buttons nested within buttons.
// When the nested button is pressed, the click event that triggered it should (in most scenarios) NOT trigger its parent button!
export function noProp(
  f?: (event: React.MouseEvent) => void
): React.MouseEventHandler {
  return (event) => {
    event.stopPropagation();
    f?.(event);
  };
}

/**
 * Extracts the file extension from a filename and returns it in uppercase.
 * Returns an empty string if no valid extension is found.
 */
export function getFileExtension(fileName: string): string {
  const idx = fileName.lastIndexOf(".");
  if (idx === -1) return "";
  const ext = fileName.slice(idx + 1).toLowerCase();
  if (ext === "txt") return "PLAINTEXT";
  return ext.toUpperCase();
}

/**
 * Centralized list of image file extensions (lowercase, no leading dots)
 */
export const IMAGE_EXTENSIONS = [
  "png",
  "jpg",
  "jpeg",
  "gif",
  "webp",
  "svg",
  "bmp",
] as const;

export type ImageExtension = (typeof IMAGE_EXTENSIONS)[number];

/**
 * Checks whether a provided extension string corresponds to an image extension.
 * Accepts values with any casing and without a leading dot.
 */
export function isImageExtension(
  extension: string | null | undefined
): boolean {
  if (!extension) {
    return false;
  }
  const normalized = extension.toLowerCase();
  return (IMAGE_EXTENSIONS as readonly string[]).includes(normalized);
}

/**
 * Checks if a filename represents an image file based on its extension.
 */
export function isImageFile(fileName: string | null | undefined): boolean {
  if (!fileName) return false;
  const lowerFileName = String(fileName).toLowerCase();
  return IMAGE_EXTENSIONS.some((ext) => lowerFileName.endsWith(`.${ext}`));
}

/**
 * Typical code/config file extensions (lowercase, no leading dots)
 */
export const CODE_EXTENSIONS = [
  "ts",
  "tsx",
  "js",
  "jsx",
  "mjs",
  "cjs",
  "py",
  "pyw",
  "java",
  "kt",
  "kts",
  "c",
  "h",
  "cpp",
  "cc",
  "cxx",
  "hpp",
  "cs",
  "go",
  "rs",
  "rb",
  "php",
  "swift",
  "scala",
  "r",
  "sql",
  "sh",
  "bash",
  "zsh",
  "yaml",
  "yml",
  "json",
  "xml",
  "html",
  "htm",
  "css",
  "scss",
  "sass",
  "less",
  "lua",
  "pl",
  "vue",
  "svelte",
  "m",
  "mm",
  "md",
  "markdown",
] as const;

/**
 * Checks if a filename represents a code/config file based on its extension.
 */
export function isCodeFile(fileName: string | null | undefined): boolean {
  if (!fileName) return false;
  const lowerFileName = String(fileName).toLowerCase();
  return CODE_EXTENSIONS.some((ext) => lowerFileName.endsWith(`.${ext}`));
}

/**
 * Returns the icon component for a file based on its name/path.
 * Used for file tree and preview tab icons.
 */
export function getFileIcon(
  fileName: string | null | undefined
): IconFunctionComponent {
  if (!fileName) return SvgFileText;
  if (/\.(xlsx?|xlsm|xlsb|ods|csv|tsv|numbers)$/i.test(fileName))
    return SvgSpreadsheetFile;
  if (/\.(mp3|wav|m4a|ogg|flac|aac|aiff?|opus|wma)$/i.test(fileName))
    return SvgAudioFile;
  if (/\.(mp4|webm|mov|m4v|avi|mkv|wmv|mpeg|mpg)$/i.test(fileName))
    return SvgVideoFile;
  if (isImageFile(fileName)) return SvgImage;
  if (/\.(pptx?|key|odp)$/i.test(fileName)) return SvgPowerpointFile;
  if (/\.(pdf|md|markdown|txt)$/i.test(fileName)) return SvgFileText;
  if (/\.html?$/i.test(fileName)) return SvgBrowserFile;
  if (isCodeFile(fileName)) return SvgCodeFile;
  return SvgFileText;
}

/**
 * Checks if a collection of files contains any non-image files.
 * Useful for determining whether image previews should be compact.
 */
export function hasNonImageFiles(
  files: Array<{ name?: string | null }>
): boolean {
  return files.some((file) => !isImageFile(file.name));
}

/**
 * Merges multiple refs into a single callback ref.
 * Useful when a component needs both an internal ref and a forwarded ref.
 */
export function mergeRefs<T>(
  ...refs: (React.Ref<T> | undefined)[]
): React.RefCallback<T> {
  return (node: T | null) => {
    refs.forEach((ref) => {
      if (typeof ref === "function") {
        ref(node);
      } else if (ref) {
        (ref as React.MutableRefObject<T | null>).current = node;
      }
    });
  };
}

export function formatCost(
  cents: number,
  locale: string = DEFAULT_LOCALE
): string {
  return new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
  }).format(cents / 100);
}

export function formatTokens(
  value: number,
  locale: string = DEFAULT_LOCALE
): string {
  return value.toLocaleString(locale);
}
