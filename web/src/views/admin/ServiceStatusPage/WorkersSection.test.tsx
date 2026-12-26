import type { CeleryStatus } from "@onyx-ai/shared/api";
import { act, render, screen, waitFor } from "@tests/setup/test-utils";
import { useSWRConfig, type ScopedMutator } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import WorkersSection from "@/views/admin/ServiceStatusPage/WorkersSection";

const CHECKED_AT = "2026-12-18T12:00:00Z";

function status(overrides: Partial<CeleryStatus> = {}): CeleryStatus {
  return {
    checked_at: CHECKED_AT,
    workers: [
      {
        name: "heavy@pod-1",
        concurrency: 1,
        queues_known: true,
        queues: ["connector_doc_permissions_sync", "connector_pruning"],
        running: [
          {
            task_name: "connector_permission_sync_generator_task",
            started_at: "2026-12-18T09:00:00Z",
          },
        ],
        reserved_count: 1,
      },
    ],
    queues: [
      {
        name: "connector_pruning",
        waiting_count: 2,
        oldest_enqueued_at: "2026-12-18T11:20:00Z",
        waiting_tasks: [
          {
            task_name: "connector_pruning_generator_task",
            count: 2,
            expired_count: 1,
          },
        ],
        read_count: 2,
        worker_names: ["heavy@pod-1"],
      },
      {
        name: "monitoring",
        waiting_count: 500,
        oldest_enqueued_at: "2026-12-16T12:00:00Z",
        waiting_tasks: [
          { task_name: "monitor_celery_queues", count: 200, expired_count: 0 },
        ],
        read_count: 200,
        worker_names: [],
      },
      {
        name: "docprocessing",
        waiting_count: 0,
        oldest_enqueued_at: null,
        waiting_tasks: [],
        read_count: 0,
        worker_names: ["heavy@pod-1"],
      },
    ],
    ...overrides,
  };
}

function serve(body: unknown, ok = true): jest.SpyInstance {
  return jest.spyOn(global, "fetch").mockResolvedValue({
    ok,
    status: ok ? 200 : 503,
    json: jest.fn().mockResolvedValue(body),
  } as unknown as Response);
}

afterEach(() => {
  jest.restoreAllMocks();
});

test("shows each worker's queues and running tasks, and the tasks that wait", async () => {
  const fetchSpy = serve(status());
  render(<WorkersSection />);

  const worker = await screen.findByTestId("service-status-worker");
  expect(fetchSpy).toHaveBeenCalledWith(SWR_KEYS.serviceStatusWorkers);
  expect(worker).toHaveTextContent("heavy@pod-1");
  expect(worker).toHaveTextContent("1 of 1");
  expect(worker).toHaveTextContent(
    "connector_permission_sync_generator_task · 3h"
  );
  expect(worker).toHaveTextContent("1 taken, not started");
  expect(worker).toHaveTextContent("connector_pruning");

  // An empty queue is left out of the waiting list.
  const queues = screen.getAllByTestId("service-status-queue");
  expect(queues).toHaveLength(2);
  expect(queues[0]).toHaveTextContent(
    "connector_pruning_generator_task · 2 (1 expired)"
  );
  expect(queues[0]).toHaveTextContent("40m");
  expect(queues[0]).not.toHaveTextContent("No worker");
  expect(queues[1]).toHaveTextContent("No worker");
  expect(queues[1]).toHaveTextContent(
    "Counted from 200 tasks, highest priority first"
  );
  expect(queues[1]).toHaveTextContent("2d");

  expect(screen.getByText("No worker reads some queues")).toBeInTheDocument();
  expect(
    screen.getByText(/Tasks in monitoring wait until you start a worker/)
  ).toBeInTheDocument();
  expect(
    screen.getByText("1 worker answered · tasks wait in 2 queues")
  ).toBeInTheDocument();
});

test("warns when no worker answers", async () => {
  serve(status({ workers: [] }));
  render(<WorkersSection />);

  expect(await screen.findByText("No worker answered")).toBeInTheDocument();
  expect(screen.queryByTestId("service-status-worker")).not.toBeInTheDocument();
  expect(
    screen.queryByText("No worker reads some queues")
  ).not.toBeInTheDocument();
});

test("shows the server's reason when the read fails", async () => {
  serve({ detail: "This deployment runs without background workers." }, false);
  render(<WorkersSection />);

  expect(
    await screen.findByText(
      "Could not read the background workers. Check that Redis is reachable."
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText("This deployment runs without background workers.")
  ).toBeInTheDocument();
});

test("keeps the last good read and warns when a later read fails", async () => {
  const fetchSpy = serve(status());
  let revalidate: ScopedMutator | undefined;
  // The test wrapper gives each test its own SWR cache, so the read again goes through it.
  function CacheHandle() {
    revalidate = useSWRConfig().mutate;
    return null;
  }
  render(
    <>
      <WorkersSection />
      <CacheHandle />
    </>
  );
  expect(await screen.findByText("heavy@pod-1")).toBeInTheDocument();

  fetchSpy.mockResolvedValue({
    ok: false,
    status: 503,
    json: jest.fn().mockResolvedValue({ detail: "Redis is down." }),
  } as unknown as Response);
  await act(async () => {
    await revalidate?.(SWR_KEYS.serviceStatusWorkers);
  });

  expect(
    await screen.findByText("Showing the last good read")
  ).toBeInTheDocument();
  expect(screen.getByText("heavy@pod-1")).toBeInTheDocument();
});

test("hides the section when the deployment runs no workers", async () => {
  jest.spyOn(global, "fetch").mockResolvedValue({
    ok: false,
    status: 400,
    json: jest.fn().mockResolvedValue({
      error_code: "FEATURE_DISABLED",
      detail: "This deployment runs without background workers.",
    }),
  } as unknown as Response);
  const { container } = render(<WorkersSection />);

  // The title shows while the read is pending, and goes once it is refused.
  expect(screen.getByText("Background Workers")).toBeInTheDocument();
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("does not claim a queue has no worker when a worker did not list its queues", async () => {
  const base = status();
  serve(
    status({
      workers: [
        ...base.workers,
        {
          name: "light@pod-2",
          concurrency: 4,
          queues_known: false,
          queues: [],
          running: [],
          reserved_count: 0,
        },
      ],
    })
  );
  render(<WorkersSection />);

  expect(
    await screen.findByText("Some workers did not list their queues")
  ).toBeInTheDocument();
  expect(screen.getByText("Queues not known")).toBeInTheDocument();
  expect(
    screen.queryByText("No worker reads some queues")
  ).not.toBeInTheDocument();
  expect(screen.queryByText("No worker")).not.toBeInTheDocument();
});

test("warns with the last read's time after a failed Refresh", async () => {
  serve(status());
  render(<WorkersSection refreshFailed />);

  expect(
    await screen.findByText("Showing the last good read")
  ).toBeInTheDocument();
});

test("calls onRead after a request, not when cached data shows", async () => {
  const fetchSpy = serve(status());
  const onRead = jest.fn();
  function Host({ show }: { show: boolean }) {
    return show ? <WorkersSection onRead={onRead} /> : null;
  }
  const { rerender } = render(<Host show />, {
    swrConfig: { dedupingInterval: 60_000 },
  });
  expect(await screen.findByText("heavy@pod-1")).toBeInTheDocument();
  await waitFor(() => expect(onRead).toHaveBeenCalledTimes(1));

  // Mounted again in the dedupe window: the cached read shows, no request runs.
  rerender(<Host show={false} />);
  rerender(<Host show />);
  expect(await screen.findByText("heavy@pod-1")).toBeInTheDocument();
  expect(fetchSpy).toHaveBeenCalledTimes(1);
  expect(onRead).toHaveBeenCalledTimes(1);
});
