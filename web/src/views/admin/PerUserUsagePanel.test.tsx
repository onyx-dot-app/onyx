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
          email: "ada@example.com",
          user: {
            id: "a1",
            email: "ada@example.com",
            personal_name: null,
            preferred_name: "Ada Lovelace",
            profile_image_file_id: null,
          },
          totals: isSummary ? TOTALS : { ...TOTALS, cost_cents: 500 },
          records: isSummary
            ? [{ model: "model-a", ...TOTALS }]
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
      ...(isSummary && {
        days: [
          { day: "2026-06-02", cost_cents: 50 },
          { day: "2026-06-03", cost_cents: 200 },
        ],
      }),
    });
  });
  const user = setupUser();
  render(
    <PerUserUsagePanel
      timeRange={{ from: new Date(2026, 5, 1), to: new Date(2026, 5, 30) }}
    />
  );

  expect(await screen.findByText("Jun 3, 2026")).toBeInTheDocument();
  expect(screen.getByText("AL")).toBeInTheDocument();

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
