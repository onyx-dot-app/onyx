"use client";

import { useSyncExternalStore } from "react";

export interface BrowserInfo {
  isSafari: boolean;
  isFirefox: boolean;
  isChrome: boolean;
  isChromium: boolean;
  isEdge: boolean;
  isOpera: boolean;
  isIOS: boolean;
  isMac: boolean;
  isWindows: boolean;
}

const DEFAULT_BROWSER_INFO: BrowserInfo = {
  isSafari: false,
  isFirefox: false,
  isChrome: false,
  isChromium: false,
  isEdge: false,
  isOpera: false,
  isIOS: false,
  isMac: false,
  isWindows: false,
};

let cachedBrowserInfo: BrowserInfo | null = null;

function readBrowserInfo(): BrowserInfo {
  if (cachedBrowserInfo) return cachedBrowserInfo;
  const userAgent = window.navigator.userAgent;

  const isEdge = /Edg/i.test(userAgent);
  const isOpera = /OPR|Opera/i.test(userAgent);
  const isFirefox = /Firefox|FxiOS/i.test(userAgent);
  const isChrome = /Chrome|CriOS/i.test(userAgent) && !isEdge && !isOpera;
  const isChromium = /Chromium/i.test(userAgent) || isChrome;
  const isSafari =
    /Safari/i.test(userAgent) &&
    !isChromium &&
    !isEdge &&
    !isOpera &&
    !isFirefox;
  const isIOS = /iPhone|iPad|iPod/i.test(userAgent);
  const isMac = /Macintosh|Mac OS X/i.test(userAgent);
  const isWindows = /Win/i.test(userAgent);

  cachedBrowserInfo = {
    isSafari,
    isFirefox,
    isChrome,
    isChromium,
    isEdge,
    isOpera,
    isIOS,
    isMac,
    isWindows,
  };
  return cachedBrowserInfo;
}

// The user agent never changes, so there is nothing to subscribe to.
const subscribe = () => () => {};

export default function useBrowserInfo(): BrowserInfo {
  return useSyncExternalStore(
    subscribe,
    readBrowserInfo,
    () => DEFAULT_BROWSER_INFO
  );
}
