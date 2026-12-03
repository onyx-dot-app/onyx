import { memo, useRef, useState } from "react";
import { SvgDownload } from "@opal/icons";
import { ImageShape } from "@/app/app/services/streamingModels";
import { FullImageModal } from "@/app/app/components/files/images/FullImageModal";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import {
  GALLERY_ALT_ATTR,
  GALLERY_IMAGE_ATTR,
  collectGallery,
  type GalleryState,
} from "@/app/app/components/files/images/gallery";
import { Button } from "@opal/components";
import { Hoverable } from "@opal/core";
import { cn, clickOnKeyDown } from "@opal/utils";
import { useTranslations } from "next-intl";

const DEFAULT_SHAPE: ImageShape = "square";

const SHAPE_CLASSES: Record<ImageShape, { container: string; image: string }> =
  {
    square: {
      container: "max-w-96 max-h-96",
      image: "max-w-96 max-h-96",
    },
    landscape: {
      container: "max-w-112 max-h-72",
      image: "max-w-112 max-h-72",
    },
    portrait: {
      container: "max-w-72 max-h-112",
      image: "max-w-72 max-h-112",
    },
  };

// Used to stop image flashing as images are loaded and response continues
const loadedImages = new Set<string>();

interface InMessageImageProps {
  fileId: string;
  fileName?: string;
  shape?: ImageShape;
}

export const InMessageImage = memo(function InMessageImage({
  fileId,
  fileName,
  shape = DEFAULT_SHAPE,
}: InMessageImageProps) {
  const t = useTranslations("chat.files");
  const triggerRef = useRef<HTMLDivElement>(null);
  const [gallery, setGallery] = useState<GalleryState | null>(null);
  const openGallery = () => setGallery(collectGallery(triggerRef.current));
  const [imageLoaded, setImageLoaded] = useState(loadedImages.has(fileId));

  const normalizedShape = SHAPE_CLASSES[shape] ? shape : DEFAULT_SHAPE;
  const { container: shapeContainerClasses, image: shapeImageClasses } =
    SHAPE_CLASSES[normalizedShape];

  const handleDownload = async (e: React.MouseEvent) => {
    e.stopPropagation(); // Prevent opening the full image modal
    const downloadName = fileName || `image-${fileId}.png`;

    try {
      const response = await fetch(buildImgUrl(fileId));
      if (!response.ok) {
        console.error("Failed to download image:", response.status);
        return;
      }
      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = downloadName;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
    } catch (error) {
      console.error("Failed to download image:", error);
    }
  };

  return (
    <>
      {gallery && (
        <FullImageModal
          images={gallery.images}
          initialIndex={gallery.index}
          open
          onOpenChange={(open) => {
            if (!open) setGallery(null);
          }}
        />
      )}

      <Hoverable.Root group="messageImage" width="fit">
        {/* The container holds its own download button, so it takes the button
            semantics rather than a <button> wrapping a <button>. */}
        <div
          ref={triggerRef}
          className={cn("relative", shapeContainerClasses)}
          role="button"
          tabIndex={0}
          aria-label={t("inMessageImage.viewFullImage.label")}
          {...{
            [GALLERY_IMAGE_ATTR]: buildImgUrl(fileId),
            [GALLERY_ALT_ATTR]: t("inMessageImage.image.alt"),
          }}
          onClick={openGallery}
          onKeyDown={(event) => clickOnKeyDown(openGallery)(event)}
        >
          {!imageLoaded && (
            <div className="absolute inset-0 bg-background-tint-02 animate-pulse rounded-lg" />
          )}

          <img
            width={1200}
            height={1200}
            alt={t("inMessageImage.image.alt")}
            onLoad={() => {
              loadedImages.add(fileId);
              setImageLoaded(true);
            }}
            className={cn(
              "object-contain object-left rtl:object-right overflow-hidden rounded-lg w-full h-full transition-opacity duration-300 cursor-pointer",
              shapeImageClasses,
              imageLoaded ? "opacity-100" : "opacity-0"
            )}
            src={buildImgUrl(fileId)}
            loading="lazy"
          />

          {/* Download button - appears on hover */}
          <div className="absolute bottom-2 end-2 z-10">
            <Hoverable.Item group="messageImage" variant="appear-on-hover">
              <Button
                icon={SvgDownload}
                tooltip={t("inMessageImage.downloadButton.tooltip")}
                onClick={handleDownload}
              />
            </Hoverable.Item>
          </div>
        </div>
      </Hoverable.Root>
    </>
  );
});
