"use client";

import type { Route } from "next";
import { isAppRoute, useNavigation } from "@opal/navigation/hooks";
import { cn } from "@opal/utils";
import {
  Badge,
  Divider,
  Button,
  Presence,
  ShadowDiv,
  Spacer,
  Text,
  TextButton,
} from "@opal/components";
// From the barrel: its arrow mirrors in a right-to-left language.
import { SvgArrowLeft } from "@opal/icons";
import SvgChevronRight from "@opal/icons/chevron-right";
import type { BadgeProps } from "@opal/components";
import type {
  IconFunctionComponent,
  RichStr,
  SizeVariants,
  Spacing,
  WithoutStyles,
} from "@opal/types";
import { spacingToRem } from "@opal/shared";
import {
  Fragment,
  HtmlHTMLAttributes,
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Content, type ContentProps } from "@opal/layouts";
import { useOpalStrings } from "@opal/strings";
import { PageLoader } from "@opal/loaders/page-loader/components";
import { ErrorState } from "@opal/layouts/states/components";
import { toPlainString } from "@opal/components/text/InlineMarkdown";

const widthClasses: Record<
  Extract<SizeVariants, "sm" | "md" | "lg" | "xl" | "full">,
  string
> = {
  sm: "w-[min(var(--app-container-sm),100%)]",
  md: "w-[min(var(--app-container-md),100%)]",
  lg: "w-[min(var(--app-container-lg),100%)]",
  xl: "w-[min(var(--app-container-xl),100%)]",
  full: "w-(--app-container-full)",
};

const maxWidthClasses = {
  sm: "max-w-(--app-container-sm)",
  md: "max-w-(--app-container-md)",
  lg: "max-w-(--app-container-lg)",
  xl: "max-w-(--app-container-xl)",
  full: "max-w-(--app-container-full)",
} satisfies Record<
  Extract<SizeVariants, "sm" | "md" | "lg" | "xl" | "full">,
  string
>;

// Above 53rem (51rem body content + 2rem gutters), a narrowGutters page is wide
// enough for a side panel; below it, the body stacks full-width.
const narrowHeaderMaxWidthClasses = {
  sm: "@min-[53rem]/settings-page:max-w-(--app-container-sm)",
  md: "@min-[53rem]/settings-page:max-w-(--app-container-md)",
  lg: "@min-[53rem]/settings-page:max-w-(--app-container-lg)",
  xl: "@min-[53rem]/settings-page:max-w-(--app-container-xl)",
  full: "max-w-(--app-container-full)",
} satisfies Record<
  Extract<SizeVariants, "sm" | "md" | "lg" | "xl" | "full">,
  string
>;

/** The page failed to load: `true`, or a description of what went wrong. */
type SettingsPageError = boolean | string | RichStr;

/** The page's state, set on `Root` and read by `Body`. */
interface SettingsPageState {
  animateEnter: boolean;
  loading: boolean;
  error: SettingsPageError;
  narrowGutters: boolean;
  fill: boolean;
  /** The header's title as text, for the error title. */
  pageTitle: string;
  setPageTitle: (title: string) => void;
}

const SettingsPageContext = createContext<SettingsPageState>({
  animateEnter: true,
  loading: false,
  error: false,
  narrowGutters: false,
  fill: false,
  pageTitle: "",
  setPageTitle: () => {},
});

interface SettingsRootProps extends WithoutStyles<
  React.HtmlHTMLAttributes<HTMLDivElement>
> {
  width?: Extract<SizeVariants, "sm" | "md" | "lg" | "xl" | "full">;
  /**
   * The body animates in with `Presence` when the page mounts; the header does
   * not. `false` renders it at once. @default true
   */
  animateEnter?: boolean;
  /**
   * The body shows the page loader in place of its children. When it turns
   * false, the children mount and animate in, so the animation plays when
   * the content is ready. @default false
   */
  loading?: boolean;
  /**
   * The page failed to load. The body shows the standard error state in place
   * of its children, titled "{header title} failed to load". A string or
   * `markdown()` is its description; `true` uses a generic one. It wins over
   * `loading`. @default false
   */
  error?: SettingsPageError;
  /** Below 816 px of page width, the header and body keep 8 px side gutters in place of 16. @default false */
  narrowGutters?: boolean;
  /**
   * The body takes the height left under the header, so content that grows
   * (see `Tabs` `fill`) fits the window. Content taller than that space
   * scrolls the page. @default false
   */
  fill?: boolean;
}

/**
 * Wrapper for settings pages. Creates a centered, scrollable container with
 * `ShadowDiv`: a shadow at the top, and a mask at the bottom, where the
 * content fades out.
 * `Header` and sticky content in the body find the scroll area by
 * `id="page-wrapper-scroll-container"` — do not remove it.
 */
function SettingsRoot({
  width = "md",
  animateEnter = true,
  loading = false,
  error = false,
  narrowGutters = false,
  fill = false,
  ...props
}: SettingsRootProps) {
  // The header reports its title here, so the body's error state can name
  // the page.
  const [pageTitle, setPageTitle] = useState("");
  const contentRef = useRef<HTMLDivElement>(null);
  return (
    <SettingsPageContext.Provider
      value={{
        animateEnter,
        loading,
        error,
        narrowGutters,
        fill,
        pageTitle,
        setPageTitle,
      }}
    >
      {/* Both gutters stay reserved, so the centered page does not shift when content grows a scrollbar. */}
      <ShadowDiv
        id="page-wrapper-scroll-container"
        containerClassName="w-full h-full"
        className="w-full h-full flex flex-col items-center [scrollbar-gutter:stable_both-edges]"
        // The bottom is the page's open end, so the content fades out there.
        variant={{ top: "shadow", bottom: "mask" }}
        // The column below keeps the window's height; the page inside it is
        // what grows.
        contentRef={contentRef}
      >
        <div
          className={cn(
            "h-full",
            widthClasses[width],
            narrowGutters && "@container/settings-page"
          )}
        >
          <div
            {...props}
            ref={contentRef}
            // The header row takes its height and the body row the rest, which a
            // grid row can resolve and grow past the window. The one column is as
            // wide as the page, so a line that cuts its text cannot widen it.
            className={
              fill
                ? "min-h-full grid grid-cols-[minmax(0,1fr)] grid-rows-[auto_1fr]"
                : undefined
            }
          />
        </div>
      </ShadowDiv>
    </SettingsPageContext.Provider>
  );
}

/** A page above the open one in a header's trail: a link with `href`, else a
 * button. */
export interface SettingsTrailItem {
  label: string | RichStr;
  /** Opens the page through the app's navigation, at the same scroll. */
  href?: string;
  /** Runs first; `event.preventDefault()` keeps a link from opening. */
  onClick?: (event: React.MouseEvent<HTMLElement>) => void;
}

/** The link back to the parent page, above a header's title: a link with
 * `href`, else a button. The header draws it; a page sets only these. */
export interface SettingsHeaderBack {
  title: string | RichStr;
  /** Opens the page through the app's navigation. */
  href?: string;
  /** Runs first; `event.preventDefault()` keeps a link from opening. */
  onClick?: (event: React.MouseEvent<HTMLElement>) => void;
}

/** A title row with an icon. */
interface SettingsHeaderTitle {
  trail?: undefined;
  icon?: IconFunctionComponent;
  /** Extra icons after `icon` in the title's icon row; see `Content`. */
  moreIcon1?: IconFunctionComponent;
  moreIcon2?: IconFunctionComponent;
  avatar?: never;
}

/** A title row that continues a trail; it has no icon. */
interface SettingsHeaderTrail {
  /**
   * The pages above this one, outermost first. The title row reads
   * `Plugins › GitHub › title` in the title's headline font, each page a
   * muted link back to it.
   */
  trail: SettingsTrailItem[];
  icon?: never;
  moreIcon1?: never;
  moreIcon2?: never;
  /** An image of the open item, such as an agent's avatar, before the
   * title. It may be a control, such as a button that changes the image. */
  avatar?: React.ReactNode;
}

export type SettingsHeaderProps = (
  | SettingsHeaderTitle
  | SettingsHeaderTrail
) & {
  title: string | RichStr;
  /** The title can be edited in place, as `Content` does it. */
  editable?: boolean;
  /** Called when the user commits a title edit; see `Content`. */
  onTitleChange?: (newTitle: string) => void | Promise<void>;
  /** Saves a title edit with Save and Cancel beside the field; see `Content`. */
  onTitleSave?: ContentProps["onTitleSave"];
  description?: string | RichStr;
  /** A status beside the title, such as Required or Needs setup. */
  badge?: BadgeProps;
  children?: React.ReactNode;
  /**
   * Controls on the right of the title block, left to right. The header lays
   * them out as a top-aligned row with a 0.5rem gap. Each element needs a
   * `key`, as in any list.
   */
  actions?: React.ReactNode[];
  stackActionsOnMobile?: boolean;
  /**
   * A link back to the parent page, at the middle of the space above the
   * title, so the title keeps its place.
   */
  back?: SettingsHeaderBack;
  /**
   * Renders a secondary Cancel as the first action. `true` goes back within
   * the app (`clampedBack`), or to `/` when the page was not reached within
   * it; a path does the same with that path as the fallback; a function
   * replaces the action.
   */
  cancel?: boolean | string | (() => void);
  divider?: boolean;
  /**
   * The 3.25rem above the title, for a header at the top of a page. `false`
   * leaves it out, for a header that a page places itself. @default true
   */
  topSpace?: boolean;
  /** Cap the header at a narrower container width, centered inside `Root`. On a `narrowGutters` root, applies only above 53rem so the header stays full-width when the body stacks. */
  width?: Extract<SizeVariants, "sm" | "md" | "lg" | "xl" | "full">;
};

/** The space above a header's title, and the height of its back button
 * (a `md` button). The button sits at the middle of that space, with the
 * rest of it in two equal gaps above and below. */
const TOP_SPACE_REM = 3.25;
const BACK_BUTTON_REM = 1.75;
const BACK_GAP_REM = (TOP_SPACE_REM - BACK_BUTTON_REM) / 2;

/**
 * Header for settings pages. It scrolls with the page: no header is sticky.
 */
function SettingsHeader({
  icon: Icon,
  avatar,
  moreIcon1,
  moreIcon2,
  title,
  description,
  badge,
  editable,
  onTitleChange,
  onTitleSave,
  children,
  actions,
  stackActionsOnMobile = false,
  back,
  trail,
  cancel = false,
  divider,
  topSpace = true,
  width,
}: SettingsHeaderProps) {
  const navigation = useNavigation();
  const strings = useOpalStrings();
  const { narrowGutters, setPageTitle } = useContext(SettingsPageContext);
  const titleText = toPlainString(title);
  // Before paint, so an error state on mount already has the page name.
  useLayoutEffect(() => {
    setPageTitle(titleText);
  }, [setPageTitle, titleText]);
  const onCancel =
    typeof cancel === "function"
      ? cancel
      : cancel === false
        ? undefined
        : () =>
            navigation.clampedBack(
              // SAFETY: a path on this origin (not `//host`) is a page of the
              // app; anything else falls back to the app's root.
              (typeof cancel === "string" &&
              cancel.startsWith("/") &&
              !cancel.startsWith("//")
                ? cancel
                : "/") as Route
            );
  const backLink =
    back?.href !== undefined && isAppRoute(back.href)
      ? navigation.linkTo(back.href)
      : undefined;
  const hasActions = !!onCancel || (!!actions && actions.length > 0);

  // Sticky content in the body (e.g. a side panel) reads this to fit the
  // visible height.
  useEffect(() => {
    const scrollContainer = document.getElementById(
      "page-wrapper-scroll-container"
    );
    if (!scrollContainer) return;

    const publish = () => {
      scrollContainer.style.setProperty(
        "--settings-scroll-height",
        `${scrollContainer.clientHeight}px`
      );
    };

    publish();
    const resizeObserver = new ResizeObserver(publish);
    resizeObserver.observe(scrollContainer);

    return () => {
      resizeObserver.disconnect();
      scrollContainer.style.removeProperty("--settings-scroll-height");
    };
  }, []);

  return (
    <div
      data-opal-settings-header
      className={cn(
        "w-full",
        width && [
          "mx-auto",
          narrowGutters
            ? narrowHeaderMaxWidthClasses[width]
            : maxWidthClasses[width],
        ]
      )}
    >
      {topSpace && <Spacer rem={back ? BACK_GAP_REM : TOP_SPACE_REM} />}
      {/* The button has 0.25rem of padding of its own, so its text starts
          where the title does. */}
      {back && (
        <div className="flex px-3 @max-[51rem]/settings-page:px-1">
          <Button
            prominence="tertiary"
            size="md"
            icon={SvgArrowLeft}
            href={back.href}
            onClick={(event) => {
              back.onClick?.(event);
              if (!event.defaultPrevented) backLink?.onClick(event);
            }}
          >
            {back.title}
          </Button>
        </div>
      )}
      {topSpace && back && <Spacer rem={BACK_GAP_REM} />}

      <div className="flex flex-col gap-6 px-4 @max-[51rem]/settings-page:px-2">
        {!trail && Icon && !stackActionsOnMobile ? (
          <div className="relative w-full">
            {hasActions && (
              <div className="absolute top-0 end-0 flex shrink-0 items-start justify-end gap-2">
                {onCancel && (
                  <Button prominence="secondary" onClick={onCancel}>
                    {strings.settingsHeaderCancel}
                  </Button>
                )}
                {actions}
              </div>
            )}
            <div aria-label="admin-page-title" className="min-w-0 w-full">
              <div className="flex items-end gap-2">
                <Content
                  font="heading-headline"
                  orientation="stacked"
                  headingLevel={1}
                  icon={Icon}
                  moreIcon1={moreIcon1}
                  moreIcon2={moreIcon2}
                  title={title}
                  description={description}
                  editable={editable}
                  onTitleChange={onTitleChange}
                  onTitleSave={onTitleSave}
                />
                {badge && <Badge {...badge} />}
              </div>
            </div>
          </div>
        ) : (
          <div
            className={cn(
              "flex w-full items-start justify-between gap-4",
              stackActionsOnMobile && "flex-col sm:flex-row"
            )}
          >
            <div aria-label="admin-page-title" className="min-w-0">
              {trail ? (
                <>
                  {/* The h1 is the open page; the pages above lead into it.
                      Every part is the title as `Content` draws it: the same
                      font, breaking a long name to fit. */}
                  <div className="flex flex-wrap items-center gap-x-1">
                    {trail.map((item, index) => (
                      <Fragment key={index}>
                        <TextButton
                          font="heading-headline"
                          wordWrap="wrap-anywhere"
                          href={item.href}
                          scroll={false}
                          onClick={item.onClick}
                        >
                          {item.label}
                        </TextButton>
                        {/* The headline's icon size: one line less 4px. */}
                        <SvgChevronRight
                          size={32}
                          className="shrink-0 stroke-text-03 rtl:rotate-180"
                        />
                      </Fragment>
                    ))}
                    {avatar}
                    {editable ? (
                      <Content
                        font="heading-headline"
                        headingLevel={1}
                        width="fit"
                        title={title}
                        editable
                        onTitleChange={onTitleChange}
                        onTitleSave={onTitleSave}
                      />
                    ) : (
                      <Text
                        as="h1"
                        font="heading-headline"
                        color="text-04"
                        wordWrap="wrap-anywhere"
                      >
                        {title}
                      </Text>
                    )}
                    {badge && <Badge {...badge} />}
                  </div>
                  {description && (
                    <Text as="p" font="secondary-body" color="text-03">
                      {description}
                    </Text>
                  )}
                </>
              ) : (
                <div className="flex items-end gap-2">
                  <Content
                    font="heading-headline"
                    orientation="stacked"
                    headingLevel={1}
                    icon={Icon}
                    moreIcon1={moreIcon1}
                    moreIcon2={moreIcon2}
                    title={title}
                    description={description}
                    editable={editable}
                    onTitleChange={onTitleChange}
                    onTitleSave={onTitleSave}
                  />
                  {badge && <Badge {...badge} />}
                </div>
              )}
            </div>
            {hasActions && (
              <div
                className={cn(
                  "flex shrink-0 items-start justify-end gap-2",
                  stackActionsOnMobile && "w-full sm:w-auto"
                )}
              >
                {onCancel && (
                  <Button prominence="secondary" onClick={onCancel}>
                    {strings.settingsHeaderCancel}
                  </Button>
                )}
                {actions}
              </div>
            )}
          </div>
        )}

        {children}
      </div>

      {divider ? (
        <>
          <Spacer rem={1.5} />
          <Divider paddingParallel={4} paddingPerpendicular={0} />
        </>
      ) : (
        <Spacer rem={0.5} />
      )}
    </div>
  );
}

type SettingsBodyProps = WithoutStyles<HtmlHTMLAttributes<HTMLDivElement>> & {
  /** Space between sections, as a spacing step (`N / 4` rem). @default 8 */
  gap?: Spacing;
  /** Space above the first section, as a spacing step. @default 6 */
  paddingTop?: Spacing;
};

/** The page body. It renders the loading state and animation set on `Root`. */
function SettingsBody({
  gap = 8,
  paddingTop = 6,
  children,
  ...props
}: SettingsBodyProps) {
  const { animateEnter, loading, error, fill, pageTitle } =
    useContext(SettingsPageContext);
  const strings = useOpalStrings();
  const content = error ? (
    <ErrorState
      title={strings.settingsBodyErrorTitle(pageTitle)}
      description={error === true ? undefined : error}
    />
  ) : loading ? (
    <PageLoader />
  ) : (
    children
  );
  const body = (
    <div
      className={cn(
        "pb-18 px-4 @max-[51rem]/settings-page:px-2 flex flex-col w-full",
        fill && "min-h-full"
      )}
      style={{ gap: spacingToRem(gap), paddingTop: spacingToRem(paddingTop) }}
      {...props}
    >
      {content}
    </div>
  );
  // Only the content animates in; the error and loading states do not.
  return animateEnter && !error && !loading ? (
    <Presence height={fill ? "full" : undefined}>{body}</Presence>
  ) : (
    body
  );
}

type SettingsLoadingProps = Pick<
  SettingsHeaderProps,
  "icon" | "title" | "description" | "divider" | "actions" | "children"
> &
  Pick<SettingsRootProps, "width"> & {
    /** The header's own `width`, where the page caps its header. */
    headerWidth?: SettingsHeaderProps["width"];
  };

/**
 * A whole settings page while it loads: its header over the page loader. For
 * a route's `loading.tsx`, so it shows the page's title before the page.
 * `actions` and `children` are the header's own, so the header has the same
 * layout as the page's header and does not move when the page comes.
 */
function SettingsLoading({
  icon,
  title,
  description,
  divider,
  actions,
  children,
  width,
  headerWidth,
}: SettingsLoadingProps) {
  return (
    <SettingsRoot width={width} loading>
      <SettingsHeader
        icon={icon}
        title={title}
        description={description}
        divider={divider}
        actions={actions}
        width={headerWidth}
      >
        {children}
      </SettingsHeader>
      <SettingsBody />
    </SettingsRoot>
  );
}

export {
  SettingsRoot as Root,
  SettingsHeader as Header,
  SettingsBody as Body,
  SettingsLoading as Loading,
};
export type { SettingsLoadingProps };
