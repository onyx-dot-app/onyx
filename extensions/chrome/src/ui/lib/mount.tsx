import { StrictMode, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import { TooltipProvider } from "@radix-ui/react-tooltip";
import { applyStoredTheme } from "@/lib/theme";
import "@/styles.css";

// Opal's Button renders a Radix Tooltip, which needs the provider above it.
export function mount(element: ReactElement): void {
  applyStoredTheme();
  const container = document.getElementById("root");
  if (!container) throw new Error("missing #root");
  createRoot(container).render(
    <StrictMode>
      <TooltipProvider>{element}</TooltipProvider>
    </StrictMode>
  );
}
