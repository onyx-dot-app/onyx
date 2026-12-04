"use client";

import useScreenSize, {
  type ScreenSize as OpalScreenSize,
} from "@opal/hooks/useScreenSize";

export type ScreenSize = Omit<OpalScreenSize, "isMounted">;
export default useScreenSize;
