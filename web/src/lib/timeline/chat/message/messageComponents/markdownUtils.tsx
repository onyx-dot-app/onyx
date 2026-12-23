import React, {
  createContext,
  useContext,
  useCallback,
  useRef,
  useMemo,
  useState,
  JSX,
} from "react";
import ReactMarkdown, {
  type Components,
  type ExtraProps,
} from "react-markdown";
import { ANSWER_REHYPE_PLUGINS } from "@/lib/answerText/rehypePlugins";
import "katex/dist/katex.min.css";
import "@/lib/answerText/styles.css";
import { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import {
  MemoizedAnchor,
  MemoizedParagraph,
} from "@/lib/timeline/chat/message/MemoizedTextComponents";
import {
  preprocessLaTeX,
  escapeIncompleteBlockMath,
  escapeIncompleteInlineMath,
} from "@/lib/timeline/chat/message/codeUtils";
import { stripPartialCitations } from "@/lib/answerText/utils";
import { AnswerCodeBlock, InlineCode } from "@/lib/answerText/codeBlocks";
import { markdownRemarkPlugins } from "@/lib/answerText/remarkPlugins";
import { transformLinkUri } from "@/lib/utils";
import { cn, clickOnKeyDown } from "@opal/utils";
import { Text } from "@opal/components";
import type { TextColor, TextFont } from "@opal/components";
import { InMessageImage } from "@/app/app/components/files/images/InMessageImage";
import { FullImageModal } from "@/app/app/components/files/images/FullImageModal";
import {
  GALLERY_ALT_ATTR,
  GALLERY_IMAGE_ATTR,
  collectGallery,
  type GalleryState,
} from "@/app/app/components/files/images/gallery";
import { extractChatImageFileId } from "@/app/app/components/files/images/utils";
import { answerVmFileUrl } from "@/lib/chat/answerVmFile";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { useTranslations } from "next-intl";
import { createCitationResolver } from "@/lib/timeline/chat/message/tableCopyUtils";
import {
  DISPLAY_MATH_COMPONENT,
  MarkdownTable,
  MarkdownTableCell,
  MarkdownTableHeaderCell,
} from "@/lib/answerText/scrollableMarkdown";

const LinkedMarkdownImage = createContext(false);

const REPORT_REMARK_PLUGINS = markdownRemarkPlugins({
  singleDollarTextMath: true,
});

export function MarkdownLinkContent({ children }: React.PropsWithChildren) {
  return (
    <LinkedMarkdownImage.Provider value>
      {children}
    </LinkedMarkdownImage.Provider>
  );
}

type MarkdownImageProps = React.ComponentProps<"img"> & ExtraProps;

export function MarkdownImage(props: MarkdownImageProps) {
  return <MarkdownImageContent key={String(props.src ?? "")} {...props} />;
}

function MarkdownImageContent({
  src: markdownSrc,
  alt,
  title,
}: MarkdownImageProps) {
  // An image of the chat's VM, such as `chart.png`, loads from the VM.
  const currentSessionId = useChatSessionStore(
    (state) => state.currentSessionId
  );
  const src =
    typeof markdownSrc === "string"
      ? (answerVmFileUrl(markdownSrc, currentSessionId) ?? markdownSrc)
      : markdownSrc;
  const linked = useContext(LinkedMarkdownImage);
  const t = useTranslations("chat.messages");
  const tFiles = useTranslations("chat.files");
  const triggerRef = useRef<HTMLSpanElement>(null);
  const [failed, setFailed] = useState(false);
  const [gallery, setGallery] = useState<GalleryState | null>(null);
  const openGallery = () => setGallery(collectGallery(triggerRef.current));

  if (typeof src !== "string" || src === "" || failed) {
    return (
      <span className="inline-block rounded-lg border border-01 px-2 py-1">
        <Text font="secondary-body" color="text-03">
          {alt
            ? t("markdownImage.unavailable.withAlt", { alt })
            : t("markdownImage.unavailable.text")}
        </Text>
      </span>
    );
  }

  const image = (
    <img
      src={src}
      alt={alt ?? ""}
      title={title}
      onError={() => setFailed(true)}
      className="h-auto max-h-[30rem] w-auto max-w-full rounded-lg object-contain"
    />
  );
  if (linked) return image;

  return (
    <>
      <span
        ref={triggerRef}
        role="button"
        tabIndex={0}
        aria-label={alt || tFiles("inMessageImage.viewFullImage.label")}
        {...{ [GALLERY_IMAGE_ATTR]: src, [GALLERY_ALT_ATTR]: alt ?? "" }}
        onClick={openGallery}
        onKeyDown={(event) => clickOnKeyDown(openGallery)(event)}
        className="block w-fit max-w-full cursor-zoom-in"
      >
        {image}
      </span>
      {gallery && (
        <FullImageModal
          images={gallery.images}
          initialIndex={gallery.index}
          open
          onOpenChange={(open) => {
            if (!open) setGallery(null);
          }}
          onCloseAutoFocus={(event) => {
            if (!triggerRef.current) return;
            event.preventDefault();
            triggerRef.current.focus();
          }}
        />
      )}
    </>
  );
}

export const processContent = (content: string): string => {
  content = stripPartialCitations(content);

  // Escape a trailing unclosed `$$` so remark-math skips it mid-stream and
  // the user sees the LaTeX source streaming as plain text. The block swaps
  // to a rendered formula the moment the closing `$$` arrives.
  content = escapeIncompleteBlockMath(content);

  const processed = preprocessLaTeX(content);
  return escapeIncompleteInlineMath(processed);
};

/**
 * Hook that provides markdown component callbacks for consistent rendering
 */
export const useMarkdownComponents = (
  state: FullChatState | undefined,
  paragraphFont?: TextFont,
  paragraphColor?: TextColor
) => {
  const paragraphCallback = useCallback(
    (props: React.ComponentProps<"p"> & ExtraProps) => (
      <MemoizedParagraph
        dir={props.dir}
        font={paragraphFont}
        color={paragraphColor}
      >
        {props.children}
      </MemoizedParagraph>
    ),
    [paragraphFont, paragraphColor]
  );

  const anchorCallback = useCallback(
    (props: React.ComponentProps<"a"> & ExtraProps) => {
      const imageFileId = extractChatImageFileId(
        props.href,
        String(props.children ?? "")
      );
      if (imageFileId) {
        return (
          <InMessageImage
            fileId={imageFileId}
            fileName={String(props.children ?? "")}
          />
        );
      }
      return (
        <MarkdownLinkContent>
          <MemoizedAnchor
            updatePresentingDocument={
              state?.setPresentingDocument || (() => {})
            }
            docs={state?.docs || []}
            userFiles={state?.userFiles || []}
            citations={state?.citations}
            href={props.href}
          >
            {props.children}
          </MemoizedAnchor>
        </MarkdownLinkContent>
      );
    },
    [
      state?.docs,
      state?.userFiles,
      state?.citations,
      state?.setPresentingDocument,
    ]
  );

  const markdownComponents = useMemo<Components>(
    () => ({
      a: anchorCallback,
      ...DISPLAY_MATH_COMPONENT,
      img: MarkdownImage,
      p: paragraphCallback,
      pre: AnswerCodeBlock,
      code: InlineCode,
      b: ({ node, className, children }) => {
        return <span className={className}>{children}</span>;
      },
      ul: ({ node, className, children, ...props }) => {
        return (
          <ul className={className} {...props}>
            {children}
          </ul>
        );
      },
      ol: ({ node, className, children, ...props }) => {
        return (
          <ol className={className} {...props}>
            {children}
          </ol>
        );
      },
      li: ({ node, className, children, ...props }) => {
        return (
          <li className={className} {...props}>
            {children}
          </li>
        );
      },
      th: MarkdownTableHeaderCell,
      td: MarkdownTableCell,
      table: (props) => (
        <MarkdownTable
          {...props}
          resolveCitation={createCitationResolver(
            state?.docs,
            state?.citations
          )}
        />
      ),
    }),
    [anchorCallback, paragraphCallback, state?.docs, state?.citations]
  );

  return markdownComponents;
};

/**
 * Renders markdown content with consistent configuration
 */
export const renderMarkdown = (
  content: string,
  markdownComponents: Components,
  textSize: string = "text-base"
): JSX.Element => {
  return (
    <div dir="auto">
      <ReactMarkdown
        className={cn(
          "response-text prose prose-onyx font-main-content-body max-w-full",
          textSize
        )}
        components={markdownComponents}
        remarkPlugins={REPORT_REMARK_PLUGINS}
        rehypePlugins={ANSWER_REHYPE_PLUGINS}
        urlTransform={transformLinkUri}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
};

/**
 * Complete markdown processing and rendering utility
 */
export const useMarkdownRenderer = (
  content: string,
  state: FullChatState | undefined,
  textSize: string
) => {
  const processedContent = processContent(content);
  const markdownComponents = useMarkdownComponents(state);

  const renderedContent = renderMarkdown(
    processedContent,
    markdownComponents,
    textSize
  );

  return {
    processedContent,
    markdownComponents,
    renderedContent,
  };
};
