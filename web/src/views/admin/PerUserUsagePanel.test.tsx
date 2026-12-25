import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import PerUserUsagePanel from "@/views/admin/PerUserUsagePanel";

const TOTALS = {
  input_tokens: 1_000,
  output_tokens: 200,
  cache_read_tokens: 0,
  cache_creation_tokens: 0,
  cost_cents: 250,
};

function respond(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as Response;
}

test("lists users from the summary and loads daily records for one user", async () => {
  const urls: string[] = [];
  jest.spyOn(global, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    urls.push(url);
    const isSummary = url.startsWith("/api/admin/usage/summary");
    return respond({
      start: "2026-06-01",
      end: "2026-06-30",
      users: [
        {
          user_id: "a1",
          email: "ada@example.com",
          totals: isSummary ? TOTALS : { ...TOTALS, cost_cents: 500 },
          records: isSummary
            ? [{ model: "model-a", flow: "CHAT", ...TOTALS }]
            : [
                {
                  model: "model-a",
                  flow: "CHAT",
                  provider: "openai",
                  incognito: false,
                  day: "2026-06-02",
                  ...TOTALS,
                },
              ],
        },
      ],
    });
  });
  const user = setupUser();
  render(
    <PerUserUsagePanel
      timeRange={{ from: new Date(2026, 5, 1), to: new Date(2026, 5, 30) }}
    />
  );

  await user.click(
    await screen.findByRole("row", {
      name: "View usage details for ada@example.com",
    })
  );

  expect(await screen.findByText("openai")).toBeInTheDocument();
  expect(
    within(screen.getByRole("dialog")).getByText("$5.00")
  ).toBeInTheDocument();
  expect(urls).toEqual([
    "/api/admin/usage/summary?start=2026-06-01&end=2026-06-30",
    "/api/admin/usage/export?start=2026-06-01&end=2026-06-30&user_id=a1",
  ]);
});
