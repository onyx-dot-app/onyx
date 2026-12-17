import { createContext } from "react";

export const WidgetSendContext = createContext<
  ((text: string) => Promise<boolean>) | null
>(null);
