export const THEMES = {
  LIGHT: "light",
  DARK: "dark",
};

export const DEFAULT_ONYX_DOMAIN = "http://localhost:3000";

export const SIDE_PANEL_PATH = "/nrf/side-panel";

// How long the Onyx page may take to report that it loaded before a page
// shows an error. A dev server or a slow network can take several seconds.
export const IFRAME_LOAD_TIMEOUT_MS = 15_000;

export const ACTIONS = {
  GET_CURRENT_ONYX_DOMAIN: "getCurrentOnyxDomain",
  OPEN_SIDE_PANEL: "openSidePanel",
  TOGGLE_NEW_TAB_OVERRIDE: "toggleNewTabOverride",
  OPEN_SIDE_PANEL_WITH_INPUT: "openSidePanelWithInput",
};

export const CHROME_SPECIFIC_STORAGE_KEYS = {
  ONYX_DOMAIN: "onyxExtensionDomain",
  USE_ONYX_AS_DEFAULT_NEW_TAB: "onyxExtensionDefaultNewTab",
  THEME: "onyxExtensionTheme",
  BACKGROUND_IMAGE: "onyxExtensionBackgroundImage",
  DARK_BG_URL: "onyxExtensionDarkBgUrl",
  LIGHT_BG_URL: "onyxExtensionLightBgUrl",
  ONBOARDING_COMPLETE: "onyxExtensionOnboardingComplete",
  BROWSER_CONTROL_DISABLED: "onyxBrowserControlDisabled",
};

export const CHROME_MESSAGE = {
  PREFERENCES_UPDATED: "PREFERENCES_UPDATED",
  ONYX_APP_LOADED: "ONYX_APP_LOADED",
  SET_DEFAULT_NEW_TAB: "SET_DEFAULT_NEW_TAB",
  LOAD_NEW_CHAT_PAGE: "LOAD_NEW_CHAT_PAGE",
  LOAD_NEW_PAGE: "LOAD_NEW_PAGE",
  AUTH_REQUIRED: "AUTH_REQUIRED",
  TAB_READING_ENABLED: "TAB_READING_ENABLED",
  TAB_READING_DISABLED: "TAB_READING_DISABLED",
  TAB_URL_UPDATED: "TAB_URL_UPDATED",
  BROWSER_CONTEXT: "BROWSER_CONTEXT",
};

export const WEB_MESSAGE = {
  PAGE_CHANGE: "PAGE_CHANGE",
};

// Port that the side panel holds open; closing the panel ends its grant.
export const SIDE_PANEL_PORT = "onyx-side-panel";

export const BROWSER_MESSAGES = {
  STOP: "onyxBrowserStop",
  STATE: "onyxBrowserState",
  // From an Onyx page or the popup: try to connect now, not at the next retry
  WAKE: "onyxBrowserWake",
};
