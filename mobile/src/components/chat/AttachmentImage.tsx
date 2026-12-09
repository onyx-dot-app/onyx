import type { ImageProps } from "expo-image";

import { BearerImage } from "@/components/ui/BearerImage";

interface AttachmentImageProps {
  fileId: string;
  size: number;
  radius?: number;
  contentFit?: ImageProps["contentFit"];
}

export function AttachmentImage({
  fileId,
  size,
  radius = 8,
  contentFit,
}: AttachmentImageProps) {
  return (
    <BearerImage
      path={`/chat/file/${fileId}`}
      size={size}
      radius={radius}
      contentFit={contentFit}
    />
  );
}
