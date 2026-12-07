import { Image, type ImageProps } from "expo-image";
import { useMemo } from "react";
import { View } from "react-native";

import { getBaseUrl } from "@/api/config";
import { useAuthToken } from "@/hooks/useAuthToken";

interface BearerImageProps {
  path: string;
  size: number;
  radius?: number;
  contentFit?: ImageProps["contentFit"];
}

export function BearerImage({
  path,
  size,
  radius = size / 2,
  contentFit = "cover",
}: BearerImageProps) {
  const token = useAuthToken();
  const baseUrl = getBaseUrl();
  const dimension = useMemo(
    () => ({ width: size, height: size, borderRadius: radius }),
    [size, radius],
  );
  const source = useMemo(
    () =>
      token
        ? {
            uri: `${baseUrl}${path}`,
            headers: { Authorization: `Bearer ${token}` },
          }
        : null,
    [baseUrl, path, token],
  );

  if (!source) {
    return <View style={dimension} className="bg-background-tint-01" />;
  }

  return (
    <Image
      source={source}
      style={dimension}
      contentFit={contentFit}
      cachePolicy="none"
    />
  );
}
