"use client";

import { useSyncExternalStore } from "react";
import {
  SMALL_BREAKPOINT_PX,
  MEDIUM_BREAKPOINT_PX,
  LARGE_BREAKPOINT_PX,
} from "@opal/constants";

export interface ScreenSize {
  width: number;
  height: number;
  isMobile: boolean;
  isSmallScreen: boolean;
  isMediumScreen: boolean;
  /**
   * `false` until the hook mounts. Before that the size flags all report
   * desktop, to keep the first client render equal to the server render.
   * Gate on this in effects that must not act on the desktop default.
   */
  isMounted: boolean;
}

const serverSize: ScreenSize = {
  width: 0,
  height: 0,
  isMobile: false,
  isSmallScreen: false,
  isMediumScreen: false,
  isMounted: false,
};
let lastSize: ScreenSize = serverSize;
const listeners = new Set<() => void>();

function readSize(): ScreenSize {
  const { innerWidth: width, innerHeight: height } = window;
  if (
    !lastSize.isMounted ||
    width !== lastSize.width ||
    height !== lastSize.height
  ) {
    lastSize = {
      width,
      height,
      isMobile: width < SMALL_BREAKPOINT_PX,
      isSmallScreen: width < MEDIUM_BREAKPOINT_PX,
      isMediumScreen: width < LARGE_BREAKPOINT_PX,
      isMounted: true,
    };
  }
  return lastSize;
}

function notifyResize() {
  listeners.forEach((notify) => notify());
}

function subscribe(notify: () => void) {
  if (listeners.size === 0) window.addEventListener("resize", notifyResize);
  listeners.add(notify);
  return () => {
    listeners.delete(notify);
    if (listeners.size === 0)
      window.removeEventListener("resize", notifyResize);
  };
}

export default function useScreenSize(): ScreenSize {
  return useSyncExternalStore(subscribe, readSize, () => serverSize);
}
