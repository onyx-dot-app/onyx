import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { Text } from "@opal/components";
import { SvgOnyxLogo } from "@opal/logos";
import { applyStoredTheme } from "@/lib/theme";
import "@/styles.css";

applyStoredTheme();

// The page script finds these elements by id and runs the iframe.
function Panel() {
  return (
    <div className="fixed inset-0 overflow-hidden">
      <div
        id="loading-screen"
        className="fixed inset-0 z-[1000] flex flex-col items-center justify-center gap-4 bg-background-neutral-00 transition-opacity duration-500"
      >
        <div className="animate-pulse">
          <SvgOnyxLogo size={56} />
        </div>
        <Text font="main-ui-action" color="text-03">
          Loading Onyx…
        </Text>
      </div>
      <iframe
        id="onyx-panel-iframe"
        title="Onyx"
        allow="clipboard-read; clipboard-write"
        className="absolute inset-0 h-full w-full border-0 opacity-0 transition-opacity duration-500"
      />
    </div>
  );
}

const container = document.getElementById("root");
if (!container) throw new Error("missing #root");
flushSync(() => createRoot(container).render(<Panel />));
void import("../../pages/panel.js");
