/** A pending backfill shows what requested it: an edit that added items, or items that Onyx found later at the source. */
import { render, screen } from "@tests/setup/test-utils";
import type { PendingBackfillSnapshot } from "@/lib/connectors/types";
import PendingBackfills from "@/views/admin/connectors/ConnectorDetailPage/PendingBackfills";

function backfill(
  overrides: Partial<PendingBackfillSnapshot> = {}
): PendingBackfillSnapshot {
  return {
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
});
