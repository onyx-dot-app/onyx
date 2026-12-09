import { act, render } from "@tests/setup/test-utils";
import { mutate } from "swr";
import { useRefreshPlaygroundTrial } from "@/lib/playground-trial/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

jest.mock("swr", () => ({
  ...jest.requireActual<typeof import("swr")>("swr"),
  mutate: jest.fn(),
}));

function Refresher() {
  useRefreshPlaygroundTrial();
  return null;
}

describe("refreshing the trial", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  test("re-reads the settings every 15 minutes, so an extension shows", () => {
    render(<Refresher />);
    expect(mutate).not.toHaveBeenCalled();

    act(() => jest.advanceTimersByTime(15 * 60 * 1000));

    expect(mutate).toHaveBeenCalledWith(SWR_KEYS.settings);
  });
});
