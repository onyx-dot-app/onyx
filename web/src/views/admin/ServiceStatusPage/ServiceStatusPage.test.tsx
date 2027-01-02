/** The page's Refresh: a failed read of the workers keeps their last read and says so. */
import type { CeleryStatus } from "@onyx-ai/shared/api";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { SWR_KEYS } from "@/lib/swr-keys";
import ServiceStatusPage from "@/views/admin/ServiceStatusPage/ServiceStatusPage";

const STATUS: CeleryStatus = {
  checked_at: "2026-12-18T12:00:00Z",
  workers: [
    {
      name: "heavy@pod-1",
      concurrency: 1,
      queues_known: true,
      queues: ["connector_pruning"],
      running: [],
      reserved_count: 0,
    },
  ],
  queues: [],
};

function respond(ok: boolean, body: unknown): Response {
  return {
    ok,
    status: ok ? 200 : 503,
    json: jest.fn().mockResolvedValue(body),
  } as unknown as Response;
}

afterEach(() => {
  jest.restoreAllMocks();
});

test("a failed Refresh of the workers keeps the last read and warns", async () => {
  jest.spyOn(toast, "error").mockReturnValue("toast");
  jest.spyOn(global, "fetch").mockImplementation((input) => {
    const url = String(input);
    if (url === SWR_KEYS.serviceStatusWorkers) {
      return Promise.resolve(respond(true, STATUS));
    }
    if (url.startsWith(SWR_KEYS.serviceStatusWorkers)) {
      return Promise.resolve(respond(false, { detail: "Redis is down." }));
    }
    // The search cluster is down too, so the page shows only the workers.
    return Promise.resolve(respond(false, { detail: "No cluster." }));
  });
  render(<ServiceStatusPage />);
  expect(await screen.findByText("heavy@pod-1")).toBeInTheDocument();
  expect(
    screen.queryByText("Showing the last good read")
  ).not.toBeInTheDocument();

  await setupUser().click(screen.getByRole("button", { name: "Refresh" }));

  expect(
    await screen.findByText("Showing the last good read")
  ).toBeInTheDocument();
  expect(screen.getByText("heavy@pod-1")).toBeInTheDocument();
  expect(toast.error).toHaveBeenCalled();
});

test("warns when the workers' Refresh fails, before the other reads finish", async () => {
  jest.spyOn(toast, "error").mockReturnValue("toast");
  let clicked = false;
  let releaseCluster: (response: Response) => void = () => {};
  jest.spyOn(global, "fetch").mockImplementation((input) => {
    const url = String(input);
    if (url === SWR_KEYS.serviceStatusWorkers) {
      return Promise.resolve(respond(true, STATUS));
    }
    if (url.startsWith(SWR_KEYS.serviceStatusWorkers)) {
      return Promise.resolve(respond(false, { detail: "Redis is down." }));
    }
    // Only the cluster read waits below; the sandbox reads on its own.
    if (url === SWR_KEYS.sandboxStatus) {
      return Promise.resolve(respond(false, { detail: "No sandbox." }));
    }
    if (!clicked) {
      return Promise.resolve(respond(false, { detail: "No cluster." }));
    }
    // After the click, the cluster read waits until the test releases it.
    return new Promise<Response>((resolve) => {
      releaseCluster = resolve;
    });
  });
  render(<ServiceStatusPage />);
  expect(await screen.findByText("heavy@pod-1")).toBeInTheDocument();

  clicked = true;
  await setupUser().click(screen.getByRole("button", { name: "Refresh" }));

  expect(
    await screen.findByText("Showing the last good read")
  ).toBeInTheDocument();
  expect(toast.error).not.toHaveBeenCalled();
  await act(async () => {
    releaseCluster(respond(false, { detail: "No cluster." }));
  });
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
});
