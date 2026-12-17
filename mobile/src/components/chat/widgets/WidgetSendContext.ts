import { createContext } from "react";
import type { SendResult } from "@/hooks/useChatController";

export const WidgetSendContext = createContext<
  ((text: string) => Promise<SendResult>) | null
>(null);
