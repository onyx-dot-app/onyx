import { SWR_KEYS } from "@/lib/swr-keys";
import { UserFileStatus, type ProjectDetails } from "@/lib/projects/types";
import { chatExamples } from "./chatExamples";
import { isFixtureId } from "./fixtureIds";
import { fixtureResponse } from "./fixtureRoutes";

it("serves project attachments, status and token counts from the same file set", async () => {
  const { projects, chats } = chatExamples(Date.now(), "member");
  const sizes = new Set<number>();
  const states = new Set<UserFileStatus>();
  const ids = new Set<string>();
  for (const project of projects) {
    const base = SWR_KEYS.userProjects + "/" + project.id;
    const { files = [] }: ProjectDetails = await fixtureResponse(
      base + "/details",
      "GET"
    ).json();
    sizes.add(files.length);
    const listing: ProjectDetails["files"] = await fixtureResponse(
      SWR_KEYS.userProjects + "/files/" + project.id,
      "GET"
    ).json();
    expect(listing?.map((file) => file.id)).toEqual(
      files.map((file) => file.id)
    );
    const { total_tokens } = await fixtureResponse(
      base + "/token-count",
      "GET"
    ).json();
    expect(total_tokens).toBe(
      files.reduce((n, file) => n + (file.token_count ?? 0), 0)
    );
    for (const file of files) {
      states.add(file.status);
      expect(file.project_id).toBe(project.id);
      expect(isFixtureId(file.id)).toBe(true);
      expect(ids.has(file.id)).toBe(false);
      ids.add(file.id);
    }
    for (const session of project.chat_sessions) {
      const messages =
        chats.find((chat) => chat.chat_session_id === session.id)?.messages ??
        [];
      for (const attachment of messages.flatMap((message) => message.files)) {
        expect(files.some((file) => file.file_id === attachment.id)).toBe(true);
        const response = fixtureResponse(
          "/api/chat/file/" + attachment.id,
          "GET"
        );
        expect(response.status).toBe(200);
        expect(await response.text()).toContain("signups");
      }
    }
  }
  expect(
    chats.some((chat) => chat.messages.some((message) => message.files.length))
  ).toBe(true);
  expect(sizes.has(0)).toBe(true);
  expect(Math.max(...sizes)).toBeGreaterThan(100);
  for (const state of [
    UserFileStatus.COMPLETED,
    UserFileStatus.PROCESSING,
    UserFileStatus.FAILED,
    UserFileStatus.INDEXING,
  ])
    expect(states.has(state)).toBe(true);
});
