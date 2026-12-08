import type { ReactNode } from "react";
import { renderHook } from "@testing-library/react";
import { NextIntlClientProvider, useFormatter } from "next-intl";
import BrowserTimeZoneProvider from "@/i18n/BrowserTimeZoneProvider";

const SENT = new Date("2026-12-08T00:07:09Z");

function formatSent(wrapInBrowserZone: boolean): string {
  function Wrapper({ children }: { children: ReactNode }) {
    // The root provider gets the server's zone, UTC in a container.
    return (
      <NextIntlClientProvider timeZone="UTC" locale="en" messages={{}}>
        {wrapInBrowserZone ? (
          <BrowserTimeZoneProvider>{children}</BrowserTimeZoneProvider>
        ) : (
          children
        )}
      </NextIntlClientProvider>
    );
  }
  const { result } = renderHook(() => useFormatter(), { wrapper: Wrapper });
  return result.current.dateTime(SENT, { timeStyle: "short" });
}

describe("BrowserTimeZoneProvider", () => {
  beforeEach(() => {
    const resolvedOptions = Intl.DateTimeFormat.prototype.resolvedOptions;
    jest
      .spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions")
      .mockImplementation(function (this: Intl.DateTimeFormat) {
        return {
          ...resolvedOptions.call(this),
          timeZone: "America/Los_Angeles",
        };
      });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("formats times in the browser's time zone", () => {
    expect(formatSent(true)).toBe("4:07 PM");
  });

  it("would show the server's UTC time without it", () => {
    expect(formatSent(false)).toBe("12:07 AM");
  });
});
