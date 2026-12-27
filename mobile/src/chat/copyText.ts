import * as Clipboard from "expo-clipboard";

import { toast } from "@/hooks/useToast";

export async function copyText(text: string): Promise<void> {
  const copied = await Clipboard.setStringAsync(text).catch(() => false);
  if (copied) toast.success("Copied");
  else toast.error("Could not copy text.");
}
