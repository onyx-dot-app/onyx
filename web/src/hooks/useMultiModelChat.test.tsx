import { act, renderHook } from "@tests/setup/test-utils";
import useMultiModelChat from "@/hooks/useMultiModelChat";
import type { LlmManager } from "@/lib/hooks";
import type { SelectedModel } from "@/sections/model-selector/MultiModelSelector";

jest.mock("@/lib/languageModels/useProviderNames", () => ({
  useProviderNames: () => undefined,
}));

function model(id: number): SelectedModel {
  return {
    name: "Provider",
    provider: "openai",
    modelName: `m${id}`,
    modelConfigurationId: id,
    displayName: `M${id}`,
  };
}

// SAFETY: the hook reads only these fields when no provider is loaded.
const llmManager = {
  llmProviders: undefined,
  currentLlm: { name: "", provider: "", modelName: "" },
  updateCurrentLlm: jest.fn(),
} as unknown as LlmManager;

interface HookProps {
  chatSessionId: string | null;
}

function renderSelection(chatSessionId: string | null) {
  const hook = renderHook(
    (props: HookProps) => useMultiModelChat(llmManager, props.chatSessionId),
    { initialProps: { chatSessionId } }
  );
  act(() => hook.result.current.addModel(model(1)));
  act(() => hook.result.current.addModel(model(2)));
  expect(hook.result.current.isMultiModelActive).toBe(true);
  return hook;
}

describe("useMultiModelChat", () => {
  test("the selection does not follow the user to a new session or another chat", () => {
    const toNewSession = renderSelection("chat-a");
    toNewSession.rerender({ chatSessionId: null });
    expect(toNewSession.result.current.isMultiModelActive).toBe(false);

    const toOtherChat = renderSelection("chat-a");
    toOtherChat.rerender({ chatSessionId: "chat-b" });
    expect(toOtherChat.result.current.isMultiModelActive).toBe(false);

    const fromNewSession = renderSelection(null);
    fromNewSession.rerender({ chatSessionId: "chat-b" });
    expect(fromNewSession.result.current.isMultiModelActive).toBe(false);
  });

  test("the chat that a send creates keeps the selection", () => {
    const { result, rerender } = renderSelection(null);
    act(() => result.current.keepForNextChat());
    rerender({ chatSessionId: "chat-new" });
    expect(result.current.isMultiModelActive).toBe(true);

    rerender({ chatSessionId: null });
    expect(result.current.isMultiModelActive).toBe(false);
  });
});
