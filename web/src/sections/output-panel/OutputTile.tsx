"use client";

import { useState, type ReactNode, type Ref } from "react";
import { useTranslations } from "next-intl";
import { Button, SelectCard, Text } from "@opal/components";
import type { RichStr } from "@opal/types";
import { Hoverable } from "@opal/core";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { SvgDownloadCloud } from "@opal/icons";
import UnseenMarker from "@/refresh-components/UnseenMarker";

/** An image thumbnail that falls back to an icon when the image fails. */
export function OutputImageThumbnail({
  src,
  fallback,
  lazy = false,
  fit = "contain",
}: {
  src: string;
  fallback: ReactNode;
  // Loads the image only near the viewport
  lazy?: boolean;
  // "page": a document's first page, which fills the tile's width from its top
  fit?: "contain" | "page";
}) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  if (failedSrc === src) return fallback;
  return (
    <img
      src={src}
      alt=""
      loading={lazy ? "lazy" : undefined}
      onError={() => setFailedSrc(src)}
      className={cn(
        "h-full w-full",
        fit === "page" ? "object-cover object-top" : "object-contain"
      )}
    />
  );
}

interface OutputTileFrameProps {
  ref?: Ref<HTMLDivElement>;
  label: string;
  name: string | RichStr;
  preview: ReactNode;
  onOpen?: () => void;
  onDownload?: () => void;
  isUnseen?: boolean;
}

/** An output tile: a thumbnail, the name under it, and a download on hover. */
export function OutputTileFrame({
  ref,
  label,
  name,
  preview,
  onOpen,
  onDownload,
  isUnseen = false,
}: OutputTileFrameProps) {
  const t = useTranslations("outputPanel.tile");
  return (
    <div className="relative">
      <Hoverable.Root group="output-tile">
        <SelectCard
          ref={ref}
          role={onOpen ? "button" : "group"}
          disabled={!onOpen}
          aria-label={label}
          state="filled"
          border="none"
          padding={2}
          rounding={3}
          onClick={onOpen}
        >
          <Section
            alignItems="stretch"
            justifyContent="start"
            height="auto"
            gap={1.5}
            className="relative min-w-0"
          >
            <Section
              height="auto"
              gap={0}
              className="aspect-[3/2] min-h-0 overflow-hidden rounded-md bg-background-neutral-03"
              aria-hidden={onOpen ? true : undefined}
            >
              {preview}
            </Section>
            {isUnseen && (
              <OutputUnseenMarker className="absolute end-2 top-2" />
            )}
            <div className="min-w-0 pe-7">
              <Text
                dir="auto"
                font="secondary-body"
                color="text-04"
                maxLines={1}
                as="p"
                wordWrap="wrap-anywhere"
              >
                {name}
              </Text>
            </div>
          </Section>
        </SelectCard>
        {onDownload && (
          <div className="absolute end-2 bottom-1">
            <Hoverable.Item group="output-tile" variant="appear-on-hover">
              <Button
                icon={SvgDownloadCloud}
                prominence="tertiary"
                size="xs"
                aria-label={t("download.label")}
                onClick={(event) => {
                  event.stopPropagation();
                  onDownload();
                }}
              />
            </Hoverable.Item>
          </div>
        )}
      </Hoverable.Root>
    </div>
  );
}

/** The marker of an output that the user has not opened. */
function OutputUnseenMarker({ className }: { className: string }) {
  const t = useTranslations("outputPanel.tile");
  return <UnseenMarker label={t("unseen")} className={className} />;
}
