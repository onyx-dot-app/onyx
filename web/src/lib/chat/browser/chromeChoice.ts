import { create } from "zustand";

/**
 * The "Your Chrome" switch of the chat that the composer starts, before it
 * exists on the server. Its first message sends the choice, which the server
 * keeps as the chat's switch (`use_chrome`).
 */
interface NewChatChromeState {
  // Undefined until the user flips the switch
  on: boolean | undefined;
  set: (on: boolean) => void;
}

export const useNewChatChrome = create<NewChatChromeState>((set) => ({
  on: undefined,
  set: (on) => set({ on }),
}));

/** The new chat's choice for its first message, which uses it up. */
export function takeNewChatChrome(): "chrome" | "sandbox" | null {
  const { on } = useNewChatChrome.getState();
  useNewChatChrome.setState({ on: undefined });
  return on === undefined ? null : on ? "chrome" : "sandbox";
}

// A chat's "Your Chrome" choice that its switch save lost, by chat. The
// chat's next message carries it until the server accepts one, and the
// chat's switch shows it meanwhile.
export const useUnsavedChrome = create<{
  choices: Record<string, "chrome" | "sandbox">;
}>(() => ({ choices: {} }));

export function keepUnsavedChrome(
  chatSessionId: string,
  choice: "chrome" | "sandbox"
): void {
  useUnsavedChrome.setState((state) => ({
    choices: { ...state.choices, [chatSessionId]: choice },
  }));
}

export function unsavedChrome(
  chatSessionId: string
): "chrome" | "sandbox" | null {
  return useUnsavedChrome.getState().choices[chatSessionId] ?? null;
}

/** The server took `choice`: drop it, unless a newer one replaced it. */
export function dropUnsavedChrome(
  chatSessionId: string,
  choice: "chrome" | "sandbox"
): void {
  if (unsavedChrome(chatSessionId) === choice)
    clearUnsavedChrome(chatSessionId);
}

/** The chat's switch was saved: a kept choice is older, so it goes. */
export function clearUnsavedChrome(chatSessionId: string): void {
  useUnsavedChrome.setState((state) => {
    const { [chatSessionId]: _dropped, ...choices } = state.choices;
    return { choices };
  });
}
