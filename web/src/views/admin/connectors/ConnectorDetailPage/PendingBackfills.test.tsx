/** A pending backfill shows what requested it: an edit that added items, or items that Onyx found later at the source. */
import { render, screen } from "@tests/setup/test-utils";
import type { PendingBackfillSnapshot } from "@onyx-ai/shared/api";
import PendingBackfills from "@/views/admin/connectors/ConnectorDetailPage/PendingBackfills";

function backfill(
  overrides: Partial<PendingBackfillSnapshot> = {}
): PendingBackfillSnapshot {
  return {
    request_id: "5f0c7a52-1f4e-4b53-9a53-0d2b6d3f1a01",
    window_start: "2025-01-01T00:00:00.000Z",
    window_end: "2026-06-01T00:00:00.000Z",
    requested_at: "2026-06-01T00:00:00.000Z",
    scoped: false,
    new_parent_count: null,
    attempt_id: null,
    failure_count: 0,
    retry_after: null,
    ...overrides,
  };
}

describe("PendingBackfills", () => {
  it("shows how many items found later a backfill reads", () => {
    render(
      <PendingBackfills backfills={[backfill({ new_parent_count: 3 })]} />
    );

    expect(screen.getByText("3 items found later")).toBeInTheDocument();
    expect(
      screen.queryByText("Added or changed items only")
    ).not.toBeInTheDocument();
  });

  it("shows one item in the singular", () => {
    render(
      <PendingBackfills backfills={[backfill({ new_parent_count: 1 })]} />
    );

    expect(screen.getByText("1 item found later")).toBeInTheDocument();
  });

  it("shows no count for a backfill that an edit requested", () => {
    render(<PendingBackfills backfills={[backfill({ scoped: true })]} />);

    expect(screen.getByText("Added or changed items only")).toBeInTheDocument();
    expect(screen.queryByText(/found later$/)).not.toBeInTheDocument();
  });

  it("shows no count for a snapshot from an API without the count", () => {
    // In a rolling deploy, the web app can get a snapshot from the API
    // version before this field.
    const { new_parent_count: _, ...older } = backfill();
    render(<PendingBackfills backfills={[older as PendingBackfillSnapshot]} />);

    expect(screen.getByText("Waits for its run.")).toBeInTheDocument();
    expect(screen.queryByText(/found later$/)).not.toBeInTheDocument();
  });

  it("lists two backfills that one run requested", () => {
    // One run that finds many items requests more than one backfill, with the
    // same window start and request time.
    const consoleError = jest.spyOn(console, "error").mockImplementation();
    render(
      <PendingBackfills
        backfills={[
          backfill({ new_parent_count: 100 }),
          backfill({
            request_id: "5f0c7a52-1f4e-4b53-9a53-0d2b6d3f1a02",
            new_parent_count: 40,
          }),
        ]}
      />
    );

    expect(screen.getByText("100 items found later")).toBeInTheDocument();
    expect(screen.getByText("40 items found later")).toBeInTheDocument();
    expect(consoleError).not.toHaveBeenCalled();
    consoleError.mockRestore();
  });
});
