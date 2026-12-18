import { chromium } from "playwright-core";
import type { BrowserContext } from "playwright-core";

export type LaunchOptions = {
  readonly binary: string;
  readonly profile: string;
  readonly args: ReadonlyArray<string>;
};

/** Launches Chrome over a pipe, so it opens no DevTools port, with its sandbox on. */
export const launchContext = (options: LaunchOptions): Promise<BrowserContext> =>
  chromium.launchPersistentContext(options.profile, {
    executablePath: options.binary,
    headless: true,
    chromiumSandbox: true,
    viewport: null,
    args: [...options.args],
    // The service closes Chrome itself on SIGTERM, so Chrome writes its cookies first.
    handleSIGINT: false,
    handleSIGTERM: false,
    handleSIGHUP: false,
  });
