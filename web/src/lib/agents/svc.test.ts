import { pinAgents } from "@/lib/agents/svc";

afterEach(() => jest.restoreAllMocks());

test("a pin save returns the list that the server saved", async () => {
  jest
    .spyOn(global, "fetch")
    .mockResolvedValue(
      new Response(JSON.stringify({ ordered_assistant_ids: [2, 1] }))
    );
  await expect(pinAgents([1, 2, 3])).resolves.toEqual([2, 1]);
});

test("a pin save that an old pod answers with null returns the sent list", async () => {
  jest.spyOn(global, "fetch").mockResolvedValue(new Response("null"));
  await expect(pinAgents([1, 2])).resolves.toEqual([1, 2]);
});
