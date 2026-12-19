/** The page's Refresh: a failed read of the workers keeps their last read and says so. */
import type { CeleryStatus } from "@onyx-ai/shared/api";
import { render, screen, setupUser } from "@tests/setup/test-utils";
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
