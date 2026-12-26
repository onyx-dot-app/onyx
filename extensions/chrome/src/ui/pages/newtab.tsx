import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { applyStoredTheme } from "@/lib/theme";
import "@/styles.css";

applyStoredTheme();

// The page script finds these elements by id and runs the iframes.
function NewTab() {
  return (
    <div className="fixed inset-0 overflow-hidden bg-background-neutral-01">
      <div
        id="background"
        className="fixed inset-0 bg-cover bg-center bg-no-repeat transition-opacity duration-500"
      />
      <div id="content" className="relative h-full w-full opacity-0 transition-opacity duration-500">
        <iframe
          id="onyx-iframe"
          title="Onyx"
          allowFullScreen
          allow="clipboard-read; clipboard-write"
          className="invisible absolute inset-0 h-full w-full border-0"
        />
      </div>
    </div>
  );
}

const container = document.getElementById("root");
if (!container) throw new Error("missing #root");
flushSync(() => createRoot(container).render(<NewTab />));
void import("../../pages/onyx_home.js");
