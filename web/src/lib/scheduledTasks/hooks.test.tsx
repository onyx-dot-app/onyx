import type { ReactNode } from "react";
import { NextIntlClientProvider } from "next-intl";
import { renderToString } from "react-dom/server";
import { renderHook } from "@testing-library/react";
import englishMessages from "@/i18n/messages/en.json";
import {
  useBrowserTimeZone,
  useScheduledTaskFormat,
} from "@/lib/scheduledTasks/hooks";

const LOCAL_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone;
// next-intl formats in the server's zone. Any zone far from the local one shows a missing override.
const SERVER_ZONE =
  LOCAL_ZONE === "Pacific/Kiritimati" ? "Etc/GMT+12" : "Pacific/Kiritimati";

function wrapper({ children }: { children: ReactNode }) {
  return (
    <NextIntlClientProvider
      locale="en"
      messages={englishMessages}
      timeZone={SERVER_ZONE}
    >
      {children}
    </NextIntlClientProvider>
  );
}

describe("useScheduledTaskFormat", () => {
  const nextRun = new Date(2026, 10, 23, 9, 0);

  it("shows weekdays at the local time of the task", () => {
    const { result } = renderHook(() => useScheduledTaskFormat(), { wrapper });

    const text = result.current.schedule({
      editor_state: {
        mode: "daily_weekly",
        payload: { time_of_day: "09:00", weekdays: [1, 2, 3, 4, 5] },
      },
      human_readable_schedule: "Every week on Monday to Friday at 9:00 AM",
    });

    expect(text).toContain("9:00");
    expect(text).toContain("Mon");
    expect(text).toContain("Fri");
    expect(text).not.toContain("Cron");
  });

  it("shows the server description of a rule that the editor cannot show", () => {
    const { result } = renderHook(() => useScheduledTaskFormat(), { wrapper });

    expect(
      result.current.schedule({
        editor_state: null,
        human_readable_schedule: "Every month on the last Friday at 9:00 AM",
      })
    ).toBe("Every month on the last Friday at 9:00 AM");
  });

  it("shows an absolute time in the browser's zone", () => {
    const { result } = renderHook(() => useScheduledTaskFormat(), { wrapper });

    expect(result.current.absolute(nextRun.toISOString())).toContain("9:00");
  });
});

describe("useBrowserTimeZone", () => {
  function TimeZone() {
    return <>{useBrowserTimeZone()}</>;
  }

  it("renders UTC on the server, so hydration matches", () => {
    expect(renderToString(<TimeZone />)).toBe("UTC");
  });

  it("gives the browser time zone on the client", () => {
    const { result } = renderHook(() => useBrowserTimeZone());

    expect(result.current).toBe(LOCAL_ZONE);
  });
});
