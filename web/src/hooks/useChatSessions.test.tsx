import { act, renderHook, waitFor } from "@testing-library/react";
import { mutate } from "swr";
import useSWRInfinite from "swr/infinite";
import { ChatSession, ChatSessionSharedStatus } from "@/app/app/types";
import type { Project } from "@/lib/projects/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { patchCachedChatSession } from "@/hooks/useChatSessions";

const session: ChatSession = {
  id: "chat",
  name: "",
  persona_id: 0,
  time_created: "",
  time_updated: "",
  shared_status: ChatSessionSharedStatus.Private,
  project_id: 1,
  current_alternate_model: "",
  current_temperature_override: null,
  current_reasoning_effort_override: null,
  current_long_context: true,
};

test("a saved override reaches the Recents feed and the project lists", async () => {
  await act(async () => {
    await mutate(
      SWR_KEYS.userProjects,
      [{ id: 1, chat_sessions: [session] } as unknown as Project],
      { revalidate: false }
    );
  });
  const recents = renderHook(() =>
    useSWRInfinite(
      (index: number) =>
        index === 0 ? `${SWR_KEYS.chatSessions}?page_size=50` : null,
      async () => ({ sessions: [session], has_more: false }),
      { revalidateOnMount: true }
    )
  );
  await waitFor(() => expect(recents.result.current.data).toBeDefined());

  act(() => patchCachedChatSession("chat", { current_long_context: false }));

  await waitFor(() =>
    expect(
      recents.result.current.data?.[0]?.sessions[0]?.current_long_context
    ).toBe(false)
  );
  // Read the project cache without a fetch.
  const projects = await mutate<Project[]>(
    SWR_KEYS.userProjects,
    (cached) => cached,
    { revalidate: false }
  );
  expect(projects?.[0]?.chat_sessions[0]?.current_long_context).toBe(false);
});
