"use client";

import { cn } from "@opal/utils";
import { useContext, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, CodePanel, DiagramPanel } from "@opal/components";
import { SvgCode, SvgTextWrap } from "@opal/icons";
import { Section } from "@opal/layouts";
import { CHAT_FIND_UNFOLD_EVENT } from "@/lib/chatFind/highlights";
import { useHighlightedLines } from "@/lib/codeHighlight/hooks";
import { RunStepOpenContext } from "@/lib/timeline/components/RunStep";

const UNTAGGED_LANGUAGE = "text";
// Longer code folds to its first lines, which fade out under a full-width
// "Show all" row; the open code ends with a "Show less" row.
const FOLD_LINE_COUNT = 24;
const PREVIEW_LINE_COUNT = 16;

interface CodeBlockBodyProps {
  code: string;
  /** The fence's language. Untagged code shows plain. */
  language?: string;
  /** A file name from the fence, shown in place of the language. */
  fileName?: string;
  /** The code still streams in: its last line shows plain. */
  streaming?: boolean;
  /** Header controls before the wrap toggle, such as a view toggle. */
  controls?: React.ReactNode;
  /** A row between the header and the code, such as a render error. */
  notice?: React.ReactNode;
  /**
   * Shown in place of the code, such as a rendered diagram. The header then
   * has no wrap toggle, and the code is not highlighted.
   */
  view?: React.ReactNode;
  /**
   * The block's card. `diagram` is a `DiagramPanel`, for a block whose
   * `view` is a `DiagramPanel.View`: the card stays while the block changes
   * between its code and its diagram. @default "code"
   */
  panel?: "code" | "diagram";
}

/**
 * A fenced code block in answer text, as an Opal `CodePanel`, so it looks
 * like code in a tool card. A block gets a title row with its file name or
 * language and a copy button; a block that shows code also gets a wrap
 * toggle, and one that shows a `view` in place of its code does not. In a
 * run step, a block without `controls` has no title row and the copy button
 * is on the code. Finished code longer than `FOLD_LINE_COUNT` lines shows its first lines until it is
 * expanded, and folds again from the row under it.
 */
export function CodeBlockBody({
  code,
  language,
  fileName,
  streaming = false,
  controls,
  notice,
  view,
  panel = "code",
}: CodeBlockBodyProps) {
  const t = useTranslations("chat.messages.codeBlock.wrapButton");
  const tRead = useTranslations("chat.toolCards.read");
  const tPayload = useTranslations("common.payloadView");
  const [wrap, setWrap] = useState(true);
  const [expanded, setExpanded] = useState(false);
  const totalLines = useMemo(() => code.split("\n").length, [code]);
  const foldable = !view && !streaming && totalLines > FOLD_LINE_COUNT;
  const folded = foldable && !expanded;
  const shownCode = useMemo(
    () => (folded ? code.split("\n", PREVIEW_LINE_COUNT).join("\n") : code),
    [code, folded]
  );
  // Find in chat counts the whole code, so the folded lines stay in the
  // document, at no height; a match in them opens the fold.
  const [foldedLines, setFoldedLines] = useState<HTMLElement | null>(null);
  useEffect(() => {
    if (!foldedLines) return;
    const unfold = () => setExpanded(true);
    foldedLines.addEventListener(CHAT_FIND_UNFOLD_EVENT, unfold);
    return () =>
      foldedLines.removeEventListener(CHAT_FIND_UNFOLD_EVENT, unfold);
  }, [foldedLines]);
  const highlight = useHighlightedLines(
    shownCode,
    view ? undefined : language,
    streaming
  );
  const html = highlight?.lines;
  const highlightedLength = highlight?.source.length ?? 0;
  const hasPlainEnd = highlightedLength < shownCode.length;
  // Each line that has a line after it is a block. In one inline flow, the
  // browser lays out the whole code again for each streamed line.
  const highlighted = useMemo(
    () =>
      html?.map((line, index) => {
        const last = index === html.length - 1 && !hasPlainEnd;
        return (
          <span
            key={index}
            className={last ? undefined : "block"}
            dangerouslySetInnerHTML={{ __html: last ? line : `${line}\n` }}
          />
        );
      }),
    [html, hasPlainEnd]
  );
  const wrapLabel = wrap ? t("unwrapLabel") : t("wrapLabel");
  // Code in the answer reads at the main UI size; in a run step it stays small.
  const inRunStep = useContext(RunStepOpenContext) !== null;

  const Header = panel === "diagram" ? DiagramPanel.Header : CodePanel.Header;
  const parts = (
    <>
      {/* In a step, the code has no title row: the step says what it is.
          Controls keep the row, which holds them. */}
      {(!inRunStep || controls) && (
        <Header
          title={fileName ?? language ?? UNTAGGED_LANGUAGE}
          icon={SvgCode}
          copyText={code}
          rightChildren={
            <>
              {controls}
              {!view && (
                <Button
                  icon={SvgTextWrap}
                  size="md"
                  prominence="internal"
                  tooltip={wrapLabel}
                  aria-label={wrapLabel}
                  onClick={() => setWrap(!wrap)}
                />
              )}
            </>
          }
        />
      )}
      {notice}
      {view ?? (
        // The code sits on the muted panel's tinted well, in the code font.
        <div className="relative rounded-08 bg-background-tint-01">
          <pre
            dir="ltr"
            className={cn(
              "answer-code-source",
              inRunStep ? "font-secondary-mono" : "font-main-ui-mono"
            )}
            data-nowrap={!wrap || undefined}
            data-copy={inRunStep || undefined}
          >
            <code>
              {highlighted ?? shownCode}
              {highlight && shownCode.slice(highlightedLength + 1)}
            </code>
          </pre>
          {inRunStep && <CodePanel.Copy copyText={code} />}
          {folded && (
            <pre
              ref={setFoldedLines}
              aria-hidden
              data-chat-find-fold="closed"
              className="m-0 h-0 overflow-hidden p-0"
            >
              {code.slice(shownCode.length + 1)}
            </pre>
          )}
          {folded && (
            <div className="absolute inset-x-0 bottom-0 h-24 rounded-b-08 bg-linear-to-b from-transparent to-background-tint-01">
              <Section justifyContent="end" alignItems="stretch">
                <CodePanel.Fold
                  folded
                  label={tRead("showAll.button")}
                  tooltip={tRead("moreLines.label", {
                    count: totalLines - PREVIEW_LINE_COUNT,
                  })}
                  onClick={() => setExpanded(true)}
                />
              </Section>
            </div>
          )}
          {foldable && expanded && (
            <CodePanel.Fold
              folded={false}
              label={tPayload("showLess.button")}
              onClick={() => setExpanded(false)}
            />
          )}
        </div>
      )}
    </>
  );

  return panel === "diagram" ? (
    <DiagramPanel>{parts}</DiagramPanel>
  ) : (
    <CodePanel
      variant="muted"
      codeFont={inRunStep ? "secondary-mono" : "main-ui-mono"}
    >
      {parts}
    </CodePanel>
  );
}

export default CodeBlockBody;
