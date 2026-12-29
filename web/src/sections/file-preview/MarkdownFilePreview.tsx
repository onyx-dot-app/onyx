"use client";

import ReactMarkdown from "react-markdown";
import type { PluggableList } from "unified";
import rehypeKatex from "rehype-katex";
import { rehypeDirection } from "@/lib/rehypeDirection";
import { transformLinkUri, URI_SCHEME_REGEX } from "@/lib/utils";
import "katex/dist/katex.min.css";
import "@/lib/answerText/styles.css";
import { AnswerCodeBlock, InlineCode } from "@/lib/answerText/codeBlocks";
import { cn } from "@opal/utils";
import { MARKDOWN_REMARK_PLUGINS } from "@/lib/answerText/remarkPlugins";

const REHYPE_PLUGINS: PluggableList = [rehypeKatex, rehypeDirection];

interface MarkdownFilePreviewProps {
  text: string;
  // A file tile's preview: the document alone, without its images or a
  // scrolling frame
  thumbnail?: boolean;
  // `page`: the document alone at reading size, for a host that draws the
  // paper around it
  variant?: "frame" | "page";
  // Run first: rehype-katex replaces the math nodes, and the source
  // positions go with them
  rehypePlugins?: PluggableList;
}

/**
 * Markdown as a document, with its fenced code as code blocks, as in chat
 * messages; a fence without a language stays plain. Raw
 * HTML in the source shows as text. Links pass `transformLinkUri` and open in
 * a new tab: a link with a scheme stays as it is, and one that starts with
 * `www.` goes to its site. Any other link, such as a path relative to the
 * file, has no target outside the file, so it shows as plain text.
 */
export function MarkdownFilePreview({
  text,
  thumbnail = false,
  variant = "frame",
  rehypePlugins,
}: MarkdownFilePreviewProps) {
  const page = variant === "page" && !thumbnail;
  const document = (
    <ReactMarkdown
      className={cn(
        "prose prose-onyx max-w-none wrap-break-word",
        thumbnail ? "text-sm" : "document-text"
      )}
      remarkPlugins={MARKDOWN_REMARK_PLUGINS}
      rehypePlugins={
        rehypePlugins ? [...rehypePlugins, ...REHYPE_PLUGINS] : REHYPE_PLUGINS
      }
      urlTransform={transformLinkUri}
      components={{
        ...(thumbnail && { img: () => null }),
        pre: AnswerCodeBlock,
        code: InlineCode,
        a: ({ href, children }) => {
          const target = href?.trim();
          const url = !target
            ? null
            : URI_SCHEME_REGEX.test(target)
              ? target
              : target.startsWith("www.")
                ? `https://${target}`
                : null;
          if (url === null) return <>{children}</>;
          return (
            <a href={url} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          );
        },
      }}
    >
      {text}
    </ReactMarkdown>
  );
  if (thumbnail || page) return document;
  return (
    <div className="h-full overflow-auto px-6 pb-16 pt-8">
      <div className="mx-auto max-w-[45rem]">{document}</div>
    </div>
  );
}
