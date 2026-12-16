"use client";

import "@opal/components/code-panel/styles.css";
import { createContext, useContext, useLayoutEffect, useRef } from "react";
import { Hoverable, Interactive } from "@opal/core";
import { Section } from "@opal/layouts";
import { Text } from "@opal/components/text/components";
import { CopyButton } from "@opal/components/buttons/copy-button/components";
import { LineLoader } from "@opal/loaders/line-loader/components";
import { Tooltip } from "@opal/components/tooltip/components";
import { ButtonLabel } from "@opal/components/buttons/button/label";
import { iconWrapper } from "@opal/components/buttons/icon-wrapper";
import SvgChevronDown from "@opal/icons/chevron-down";
import SvgChevronUp from "@opal/icons/chevron-up";
import type { IconFunctionComponent, RichNodes, RichStr } from "@opal/types";

/**
 * A line's role. `context` is plain code; `added` and `removed` are diff
 * lines, tinted and marked `+` / `-`; `note` is a full-width line such as
 * "12 unchanged lines".
 */
type CodePanelLineKind = "context" | "added" | "removed" | "note";

interface CodePanelLine {
  /** The line: plain text, or highlighted markup. */
  content: React.ReactNode;
  /** Shown in the gutter when the lines show numbers. */
  number?: number;
  /** @default "context" */
  kind?: CodePanelLineKind;
}

interface CodePanelProps {
  /** The panel's parts, top to bottom: a header, lines, output, a footer. */
  children: React.ReactNode;
  /**
   * No border or rounded corners, for a panel that fills a pane of another
   * frame. @default false
   */
  bare?: boolean;
  /**
   * Corner radius. `md` (8px) sits inside a 12px card with 4px of padding;
   * `lg` (12px) stands on its own, e.g. in answer text. @default "md"
   */
  rounding?: "md" | "lg";
  /**
   * `bordered` is a bordered panel with a filled title row. `muted` is a
   * white card with no border, a plain title row and the code on a tinted
   * well, for code in answer text. @default "bordered"
   */
  variant?: "bordered" | "muted";
  /**
   * The code's type: `secondary-mono` (12/16) in a card, `main-ui-mono`
   * (14/20) for code that stands in answer text. @default "secondary-mono"
   */
  codeFont?: "secondary-mono" | "main-ui-mono";
}

interface CodePanelHeaderProps {
  /** What the panel shows, such as a file path or a language. */
  title: string | RichStr;
  /** Controls before the copy button, such as stats or a view toggle. */
  rightChildren?: React.ReactNode;
  /** Adds a copy button at the end of the row, which copies this text. */
  copyText?: string;
  /**
   * Size of the header's buttons: `xs` (20px) in a card, `sm` (24px) or
   * `md` (28px) in a panel that stands on its own. @default "xs"
   */
  controlSize?: "xs" | "sm" | "md";
  /** An icon before the title. Shown only in a `muted` panel. */
  icon?: IconFunctionComponent;
  /**
   * The title's text style in a `muted` panel: `secondary-body` for a title
   * between the blocks of a step. @default "main-ui-muted"
   */
  titleFont?: "main-ui-muted" | "secondary-body";
}

interface CodePanelLinesProps {
  lines: CodePanelLine[];
  /** Shows each line's `number` in a gutter. @default false */
  lineNumbers?: boolean;
  /** Shows a `+` / `-` column for diff lines. @default false */
  markers?: boolean;
  /**
   * Adds a copy button at the top end, which copies this text. It shows on
   * hover, and always in a `muted` panel. For a panel without a header; a
   * header has its own.
   */
  copyText?: string;
  /**
   * Grow with the lines instead of scrolling past 24rem, e.g. for code in
   * answer text, whose page scrolls. @default false
   */
  grow?: boolean;
  /**
   * Wrap long lines to fit the panel. Off, a long line scrolls sideways.
   * @default true
   */
  wrap?: boolean;
}

interface CodePanelColumnsProps {
  /** Two `CodePanel.Lines`, side by side, e.g. a split diff. */
  children: React.ReactNode;
}

interface CodePanelOutputProps {
  /** The output text, or styled nodes made with `richNodes()`. */
  children?: string | RichNodes;
  /** Adds a copy button at the top end, which copies this text. */
  copyText?: string;
  /** Error output: red text on a red tint. @default false */
  error?: boolean;
  /**
   * The output is still awaited: a line shimmer in place of the text.
   * @default false
   */
  loading?: boolean;
  /**
   * Keep the newest output in view as it streams in, until the user scrolls
   * up to read earlier output. @default false
   */
  follow?: boolean;
}

interface CodePanelContentProps {
  /** Any content, such as links or a progress indicator. */
  children: React.ReactNode;
  /** Adds a copy button at the top end, which copies this text. */
  copyText?: string;
}

interface CodePanelFooterProps {
  title: string | RichStr;
  /** Controls at the end of the row, such as "Show all". */
  rightChildren?: React.ReactNode;
}

interface CodePanelCopyProps {
  /** The text the button copies. */
  copyText: string;
}

interface CodePanelFoldProps {
  /** E.g. "Show all" while folded, "Show less" while open. */
  label: string | RichStr;
  /** Folded code shows a down chevron; open code an up chevron. */
  folded: boolean;
  tooltip?: string;
  onClick: () => void;
}

// ---------------------------------------------------------------------------
// Parts
// ---------------------------------------------------------------------------

/**
 * A bordered panel for code: an optional title row, lines with optional
 * numbers and diff markers, output, and a footer. Each part after the first
 * draws a divider above itself.
 */
const CodePanelVariantContext =
  createContext<NonNullable<CodePanelProps["variant"]>>("bordered");

function CodePanelRoot({
  children,
  bare = false,
  rounding = "md",
  variant = "bordered",
  codeFont = "secondary-mono",
}: CodePanelProps) {
  return (
    <CodePanelVariantContext.Provider value={variant}>
      <div
        className="opal-code-panel"
        data-bare={bare || undefined}
        data-rounding={rounding}
        data-variant={variant}
        data-code-font={codeFont}
      >
        {children}
      </div>
    </CodePanelVariantContext.Provider>
  );
}

/** The title row: a title, controls, and an optional copy button. */
function CodePanelHeader({
  title,
  rightChildren,
  copyText,
  controlSize = "xs",
  icon: Icon,
  titleFont = "main-ui-muted",
}: CodePanelHeaderProps) {
  const muted = useContext(CodePanelVariantContext) === "muted";
  return (
    <div className="opal-code-panel-header">
      <Section
        flexDirection="row"
        justifyContent="between"
        height="fit"
        gap={2}
      >
        <div className="opal-code-panel-title">
          {muted ? (
            // The icon's end margin sets the space to the title text.
            <Section
              flexDirection="row"
              justifyContent="start"
              height="fit"
              gap={0}
            >
              {Icon && (
                <span className="opal-code-panel-title-icon">
                  <Icon size={16} className="stroke-text-03" />
                </span>
              )}
              <Text
                as="p"
                font={titleFont}
                color="text-03"
                maxLines={1}
                overflowTooltip
              >
                {title}
              </Text>
            </Section>
          ) : (
            <Text
              as="p"
              font="secondary-mono"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {title}
            </Text>
          )}
        </div>
        {(rightChildren || copyText !== undefined) && (
          <div
            className="opal-code-panel-controls"
            data-control-size={controlSize}
          >
            {rightChildren}
            {copyText !== undefined && (
              <CopyButton
                getCopyText={() => copyText}
                size={controlSize}
                prominence="internal"
              />
            )}
          </div>
        )}
      </Section>
    </div>
  );
}

const MARKERS: Record<CodePanelLineKind, string> = {
  context: " ",
  added: "+",
  removed: "-",
  note: "",
};

/** The code, one row per line, scrolling past 24rem. */
function CodePanelLines({
  lines,
  lineNumbers = false,
  markers = false,
  copyText,
  grow = false,
  wrap = true,
}: CodePanelLinesProps) {
  const columns = 1 + (lineNumbers ? 1 : 0) + (markers ? 1 : 0);
  const table = (
    <div
      dir="ltr"
      className="opal-code-panel-lines"
      data-grow={grow || undefined}
      data-nowrap={!wrap || undefined}
    >
      <table>
        <tbody>
          {lines.map((line, index) => {
            const kind = line.kind ?? "context";
            return (
              <tr key={index} data-kind={kind}>
                {kind === "note" ? (
                  <td colSpan={columns} className="opal-code-panel-note">
                    {line.content}
                  </td>
                ) : (
                  <>
                    {lineNumbers && (
                      <td className="opal-code-panel-number">
                        {line.number ?? ""}
                      </td>
                    )}
                    {markers && (
                      <td className="opal-code-panel-marker">
                        {MARKERS[kind]}
                      </td>
                    )}
                    <td className="opal-code-panel-code">
                      {line.content === "" ? " " : line.content}
                    </td>
                  </>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );

  return <Copyable copyText={copyText}>{table}</Copyable>;
}

/**
 * The copy button of a well, at its top end. The well is `relative`. In a
 * `muted` panel the button always shows; in a `bordered` one, on hover.
 */
function CodePanelCopy({ copyText }: CodePanelCopyProps) {
  const muted = useContext(CodePanelVariantContext) === "muted";
  const button = (
    <div className="opal-code-panel-copy">
      <CopyButton
        getCopyText={() => copyText}
        size={muted ? "sm" : "2xs"}
        prominence={muted ? "internal" : "tertiary"}
      />
    </div>
  );
  return muted ? (
    button
  ) : (
    <Hoverable.Item group="code-panel">{button}</Hoverable.Item>
  );
}

/** A well with a copy button at its top end, when it has text to copy. */
function Copyable({
  copyText,
  children,
}: {
  copyText: string | undefined;
  children: React.ReactNode;
}) {
  if (copyText === undefined) return children;
  return (
    <Hoverable.Root group="code-panel">
      <div className="opal-code-panel-copyable">
        {children}
        <CodePanelCopy copyText={copyText} />
      </div>
    </Hoverable.Root>
  );
}

/** Two sets of lines side by side, scrolling together. */
function CodePanelColumns({ children }: CodePanelColumnsProps) {
  return <div className="opal-code-panel-columns">{children}</div>;
}

/** Output under the code, or error output. */
function CodePanelOutput({
  children,
  copyText,
  error = false,
  loading = false,
  follow = false,
}: CodePanelOutputProps) {
  const ref = useRef<HTMLDivElement>(null);
  // Whether the view is at the bottom; scrolling up leaves it there.
  const atBottom = useRef(true);
  useLayoutEffect(() => {
    const output = ref.current;
    if (follow && atBottom.current && output) {
      output.scrollTop = output.scrollHeight;
    }
  }, [children, follow]);
  return (
    <Copyable copyText={copyText}>
      <div
        ref={ref}
        dir="ltr"
        className="opal-code-panel-output"
        data-error={error}
        onScroll={(event) => {
          const output = event.currentTarget;
          atBottom.current =
            output.scrollHeight - output.scrollTop - output.clientHeight < 8;
        }}
      >
        {loading ? (
          <LineLoader width="2/3" />
        ) : (
          <Text
            as="p"
            font="secondary-mono"
            color={error ? "status-error-05" : "text-03"}
          >
            {children}
          </Text>
        )}
      </div>
    </Copyable>
  );
}

/** A padded row for content that is not code or output, such as links. */
function CodePanelContent({ children, copyText }: CodePanelContentProps) {
  return (
    <Copyable copyText={copyText}>
      <div className="opal-code-panel-content">{children}</div>
    </Copyable>
  );
}

/** A closing row, such as "12 more lines" and a button to show them. */
function CodePanelFooter({ title, rightChildren }: CodePanelFooterProps) {
  return (
    <div className="opal-code-panel-footer">
      <Section
        flexDirection="row"
        justifyContent="between"
        height="fit"
        gap={2}
      >
        <Text font="secondary-body" color="text-02">
          {title}
        </Text>
        {rightChildren}
      </Section>
    </div>
  );
}

/**
 * A full-width row that shows the rest of folded code or folds it again: a
 * medium tertiary control whose chevron sits on the code's start and whose
 * label starts one indent rail in, as the header's title does.
 */
function CodePanelFold({
  label,
  folded,
  tooltip,
  onClick,
}: CodePanelFoldProps) {
  return (
    <Tooltip tooltip={tooltip} side="top">
      <Interactive.Stateless
        type="button"
        variant="default"
        prominence="tertiary"
        onClick={onClick}
      >
        <Interactive.Container
          type="button"
          size="md"
          width="full"
          justifyContent="start"
          rounding={2}
        >
          <Section
            flexDirection="row"
            justifyContent="start"
            width="fit"
            height="fit"
            gap={0}
          >
            {/* The label starts where the title row's text does. */}
            <span className="opal-code-panel-fold-icon">
              {iconWrapper(folded ? SvgChevronDown : SvgChevronUp, "md", true)}
            </span>
            <ButtonLabel
              font="secondary-action"
              disabled={false}
              responsiveHide={false}
            >
              {label}
            </ButtonLabel>
          </Section>
        </Interactive.Container>
      </Interactive.Stateless>
    </Tooltip>
  );
}

const CodePanel = Object.assign(CodePanelRoot, {
  Header: CodePanelHeader,
  Lines: CodePanelLines,
  Columns: CodePanelColumns,
  Output: CodePanelOutput,
  Content: CodePanelContent,
  Footer: CodePanelFooter,
  Copy: CodePanelCopy,
  Fold: CodePanelFold,
});

export {
  CodePanel,
  type CodePanelProps,
  type CodePanelHeaderProps,
  type CodePanelLinesProps,
  type CodePanelColumnsProps,
  type CodePanelOutputProps,
  type CodePanelContentProps,
  type CodePanelFooterProps,
  type CodePanelCopyProps,
  type CodePanelFoldProps,
  type CodePanelLine,
  type CodePanelLineKind,
};
