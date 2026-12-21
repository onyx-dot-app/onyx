import { renderHook } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { useLibraryModifiedLabel } from "@/lib/library/labelHooks";

const MESSAGES = {
  library: {
    table: {
      modified: {
        justNow: "Just now",
        minutesAgo: "{count} min ago",
        today: "Today {time}",
      },
    },
  },
};

function wrapper({ children }: { children: ReactNode }) {
  return (
    <NextIntlClientProvider
      locale="en"
      messages={MESSAGES}
      // The app formats in the browser's zone, as the day math does.
      timeZone={Intl.DateTimeFormat().resolvedOptions().timeZone}
    >
      {children}
    </NextIntlClientProvider>
  );
}

const NOW = new Date(2026, 11, 3, 15, 30);

function label(updatedAt: Date): string {
  const { result } = renderHook(() => useLibraryModifiedLabel(), { wrapper });
  return result.current(updatedAt.toISOString(), NOW);
}

test("names recent changes relative to now", () => {
  expect(label(new Date(2026, 11, 3, 15, 29, 40))).toBe("Just now");
  expect(label(new Date(2026, 11, 3, 15, 28))).toBe("2 min ago");
  expect(label(new Date(2026, 11, 3, 9, 5))).toMatch(/^Today /);
});

test("names a day this week by weekday, older days by date", () => {
  expect(label(new Date(2026, 10, 27, 17, 2))).toMatch(/^Fri /);
  expect(label(new Date(2026, 10, 10, 8, 0))).toBe("Nov 10");
  expect(label(new Date(2025, 10, 10, 8, 0))).toBe("Nov 10, 2025");
});
