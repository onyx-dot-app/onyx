"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgZoomIn, SvgZoomOut } from "@opal/icons";
import { cn } from "@opal/utils";
import FloatingFooter from "@/sections/file-preview/FloatingFooter";

// Shows where an image is transparent
const CHECKERBOARD = {
  backgroundImage:
    "conic-gradient(var(--background-neutral-02) 25%, var(--background-neutral-00) 0 50%, var(--background-neutral-02) 0 75%, var(--background-neutral-00) 0)",
  backgroundSize: "1rem 1rem",
};

interface ImagePreviewProps {
  src: string;
  fileName: string;
  // The footer's actions, after the size toggle. A page has no footer.
  actions?: ReactNode;
  // The browser cannot draw the image, as for HEIC or TIFF
  onError: () => void;
  // `page`: a card on a checkerboard that fills its host, with the size
  // toggle over its top corner and on a click of the image
  variant?: "panel" | "page";
}

/** An image, fit to the preview or at its own size in a scrolling view. */
export function ImagePreview({
  src,
  fileName,
  actions,
  onError,
  variant = "panel",
}: ImagePreviewProps) {
  const t = useTranslations("chat.filePreview");
  const [loaded, setLoaded] = useState(false);
  const [actualSize, setActualSize] = useState(false);
  const toggle = () => setActualSize((value) => !value);

  if (variant === "page") {
    const label = t(actualSize ? "image.fit.label" : "image.actualSize.label");
    return (
      <div
        data-testid="file-preview-image-page"
        className={cn(
          "relative min-h-0 flex-1 rounded-12 shadow-02",
          actualSize ? "overflow-auto" : "overflow-hidden"
        )}
        style={CHECKERBOARD}
      >
        <div className="absolute end-2 top-2 z-10">
          <Button
            prominence="secondary"
            size="md"
            aria-pressed={actualSize}
            onClick={toggle}
          >
            {label}
          </Button>
        </div>
        {/* oxlint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-noninteractive-element-interactions -- the Button above is the keyboard path */}
        <img
          src={src}
          alt={fileName}
          title={label}
          onError={onError}
          onClick={toggle}
          className={cn(
            "block",
            actualSize
              ? "m-auto max-w-none cursor-zoom-out"
              : "h-full w-full cursor-zoom-in object-contain p-6"
          )}
        />
      </div>
    );
  }

  return (
    <>
      <Section
        justifyContent={actualSize ? "start" : "center"}
        alignItems={actualSize ? "start" : "center"}
        padding={4}
        className="relative overflow-auto"
      >
        {!loaded && (
          <div className="absolute">
            <Text as="p" font="secondary-body" color="text-03">
              {t("image.loading.label")}
            </Text>
          </div>
        )}
        <img
          src={src}
          alt={fileName}
          className={cn(
            "rounded-08 transition-opacity",
            // At its own size, the margin scrolls the image's bottom clear of
            // the footer, as the Word and Markdown previews' bottom padding
            // does. Section has no bottom-only padding.
            actualSize
              ? "mb-12 max-w-none"
              : "max-h-full max-w-full object-contain",
            loaded ? "opacity-100" : "opacity-0"
          )}
          onLoad={() => setLoaded(true)}
          onError={onError}
        />
      </Section>
      <FloatingFooter
        left={
          loaded && (
            <div className="rounded-12 bg-background-tint-00 p-1 shadow-lg">
              <Button
                prominence="tertiary"
                size="md"
                icon={actualSize ? SvgZoomOut : SvgZoomIn}
                aria-pressed={actualSize}
                onClick={toggle}
              >
                {t("image.actualSize.label")}
              </Button>
            </div>
          )
        }
        right={actions}
      />
    </>
  );
}
