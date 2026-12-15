"use client";

import "@/lib/answerText/styles.css";
import { Fragment, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, CodePanel } from "@opal/components";
import { SvgTextWrap } from "@opal/icons";
import { useHighlightedLines } from "@/lib/codeHighlight/hooks";

const UNTAGGED_LANGUAGE = "text";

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
   * With `view`: the code shows too, after it, with a wrap toggle and
   * highlighting. The caller hides its view, which stays mounted.
   */
  codeShown?: boolean;
}

/**
 * A fenced code block in answer text, as an Opal `CodePanel`, so it looks
 * like code in a tool card. Every block gets a title row with its file name
 * or language and a copy button; a block that shows code also gets a wrap
 * toggle, and one that shows a `view` in place of its code does not.
 */
export function CodeBlockBody({
  code,
  language,
  fileName,
  streaming = false,
  controls,
  notice,
  view,
  codeShown = false,
}: CodeBlockBodyProps) {
  const t = useTranslations("chat.messages.codeBlock.wrapButton");
  const [wrap, setWrap] = useState(true);
  const showsCode = !view || codeShown;
  const highlight = useHighlightedLines(
    code,
    showsCode ? language : undefined,
    streaming
  );
  const html = highlight?.lines;
  const highlighted = useMemo(
    () =>
      html?.map((line, index) => (
        <Fragment key={index}>
          {index > 0 && "\n"}
          <span dangerouslySetInnerHTML={{ __html: line }} />
        </Fragment>
      )),
    [html]
  );
  const wrapLabel = wrap ? t("unwrapLabel") : t("wrapLabel");

  return (
    <CodePanel>
      <CodePanel.Header
        title={fileName ?? language ?? UNTAGGED_LANGUAGE}
        copyText={code}
        rightChildren={
          <>
            {controls}
            {showsCode && (
              <Button
                icon={SvgTextWrap}
                size="2xs"
                prominence="tertiary"
                tooltip={wrapLabel}
                aria-label={wrapLabel}
                onClick={() => setWrap(!wrap)}
              />
            )}
          </>
        }
      />
      {notice}
      {view}
      {showsCode && (
        <pre
          dir="ltr"
          className="answer-code-source"
          data-nowrap={!wrap || undefined}
        >
          <code>
            {highlighted ?? code}
            {highlight && code.slice(highlight.source.length)}
          </code>
        </pre>
      )}
    </CodePanel>
  );
}

export default CodeBlockBody;
