import { createContext } from "react";

/**
 * Sends a visual's message as the user's next message; resolves to false
 * when the chat did not take it. The chat page provides it. A view without
 * a composer, such as a shared chat, does not, and visuals there send
 * nothing.
 */
export const WidgetSendContext = createContext<
  ((text: string) => Promise<boolean>) | null
>(null);
