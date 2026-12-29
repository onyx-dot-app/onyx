import { act, render, screen } from "@tests/setup/test-utils";
import { SWRConfig } from "swr";
import HealthBanner from "@/sections/banners/HealthBanner";

const COVER = /the backend is currently unavailable/i;

function renderBanner() {
  return render(
    <SWRConfig value={{ provider: () => new Map(), shouldRetryOnError: true }}>
      <HealthBanner />
    </SWRConfig>
  );
}

function pass(ms: number) {
  return act(() => jest.advanceTimersByTimeAsync(ms));
}

describe("HealthBanner", () => {
  let healthy: boolean;
  let checks: number;

  beforeEach(() => {
    jest.useFakeTimers();
    healthy = true;
    checks = 0;
    jest.spyOn(document, "hidden", "get").mockReturnValue(false);
    jest.spyOn(global, "fetch").mockImplementation(async () => {
      checks += 1;
      return new Response("{}", { status: healthy ? 200 : 502 });
    });
  });

  afterEach(() => {
    jest.useRealTimers();
    jest.restoreAllMocks();
  });

  it("renders nothing and does not poll when the backend is healthy", async () => {
    const { container } = renderBanner();
    await pass(60_000);
    expect(container).toBeEmptyDOMElement();
    expect(checks).toBe(1);
  });

  it("goes within 4.5 seconds after a long outage, and asks at a steady pace", async () => {
    healthy = false;
    renderBanner();
    await pass(120_000);
    expect(screen.getByText(COVER)).toBeInTheDocument();
    expect(checks).toBeGreaterThan(120 / 4.5);
    expect(checks).toBeLessThan(120 / 1.5);

    healthy = true;
    await pass(4500);
    expect(screen.queryByText(COVER)).not.toBeInTheDocument();
    const afterRecovery = checks;
    await pass(60_000);
    expect(checks).toBe(afterRecovery);
  });
});
