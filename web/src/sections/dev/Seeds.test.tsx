import { SWR_KEYS } from "@/lib/swr-keys";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { chatExamples } from "@/lib/dev/chatExamples";
import { fixtureResponse } from "@/lib/dev/fixtureRoutes";
import {
  agents,
  integrations,
  skills,
  automations,
} from "@/lib/dev/catalogExamples";
import { listAfterClear, pageCollections } from "./Seeds";
import { processRawChatHistory } from "@/app/app/services/lib";
import { getLatestMessageChain } from "@/app/app/services/messageTree";

it("opens every seeded chat and project through its ordinary detail route", async () => {
  const { projects, chats } = chatExamples(Date.now(), "member");
  const all = projects.flatMap((p) => p.chat_sessions);
  expect(new Set(all.map((s) => s.id)).size).toEqual(chats.length);
  for (const session of all) {
    const res = fixtureResponse(
      "/api/chat/get-chat-session/" + session.id,
      "GET"
    );
    const chat = await res.json();
    const chain = getLatestMessageChain(
      processRawChatHistory(chat.messages, chat.packets)
    );
    expect(chain.at(-1)?.packets.length).toBeGreaterThan(0);
  }
  expect(projects.filter((p) => p.chat_sessions.length === 0)).toHaveLength(1);
  for (const project of projects) {
    expect(project.chat_sessions.length).not.toBe(1);
    expect(project.instructions).toBeTruthy();
    expect(
      fixtureResponse("/api/user/projects/" + project.id, "DELETE").status
    ).toBe(409);
  }
});
it("selects page-specific seeds with list and detail content", () => {
  expect(pageCollections("/app/customize/plugins", false)[0]).toBe("plugins");
  expect(pageCollections("/app/automations", false)).toEqual(["automations"]);
  expect(pageCollections("/app", true)).toEqual(["agents"]);
  expect(agents.every((a) => a.starter_messages?.length)).toBe(true);
  expect(
    automations(Date.now()).some((t) => t.last_run?.status === "FAILED")
  ).toBe(true);
  expect(skills.some((s) => s.plugin?.skills.length)).toBe(true);
  expect(integrations.some((i) => i.status.state === "connected")).toBe(true);
});

it("serves valid detail routes for all seeded collections and leaves ordinary IDs alone", async () => {
  expect(isFixtureId("efc9c2f2-176e-4274-8e4a-75e0c8eb7804")).toBe(false);
  expect(isFixtureId(14)).toBe(false);
  for (const item of skills) {
    expect(item.id).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
    );
    expect(isFixtureId(item.id)).toBe(true);
    expect(
      await fixtureResponse(SWR_KEYS.userSkill(item.id), "GET").json()
    ).toMatchObject({ name: item.name });
  }
  for (const agent of agents) {
    expect(isFixtureId(agent.id)).toBe(true);
    expect(
      await fixtureResponse(
        SWR_KEYS.llmProvidersForAgent(agent.id),
        "GET"
      ).json()
    ).toMatchObject({ providers: [] });
  }
  for (const item of integrations) {
    expect(isFixtureId(item.id)).toBe(true);
    expect(
      await fixtureResponse(SWR_KEYS.integration(item.id), "GET").json()
    ).toMatchObject({ name: item.name });
  }
  for (const task of automations(Date.now())) {
    expect(isFixtureId(task.id)).toBe(true);
    expect(
      await fixtureResponse(SWR_KEYS.chatScheduledTask(task.id), "GET").json()
    ).toMatchObject({ name: task.name });
  }
});

it("serves each bundled skill's own instructions and rejects unknown children", async () => {
  const instructions = new Set<string>();
  for (const plugin of skills.filter((s) => s.plugin)) {
    for (const child of plugin.plugin!.skills) {
      const response = fixtureResponse(
        SWR_KEYS.userSkillPreview(plugin.id, child.path),
        "GET"
      );
      const preview = await response.json();
      expect(preview.name).toEqual(child.name);
      expect(preview.instructions_markdown).not.toEqual(
        plugin.instructions_markdown
      );
      instructions.add(preview.instructions_markdown);
    }
    expect(
      fixtureResponse(SWR_KEYS.userSkillPreview(plugin.id, "missing"), "GET")
        .status
    ).toBe(404);
  }
  expect(instructions.size).toBe(
    skills.flatMap((s) => s.plugin?.skills ?? []).length
  );
});

it.each(["skills", "plugins", "integrations"])(
  "returns a cleared %s detail to its own list",
  (section) => {
    const list = `/app/customize/${section}`;
    expect(listAfterClear(`${list}/9860000300`)).toBe(list);
  }
);
