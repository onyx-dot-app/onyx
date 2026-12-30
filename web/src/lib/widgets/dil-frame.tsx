import { Component, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { NextIntlClientProvider } from "next-intl";
import { TooltipProvider } from "@radix-ui/react-tooltip";
import type { WidgetTheme } from "@onyx-ai/shared/widgets";
import messages from "@/i18n/messages/en.json";
import { DilAnswer } from "@/lib/answerText/interactive/DilAnswer";
import { DilState } from "@/lib/answerText/interactive/state";
import { WidgetSendContext } from "@/lib/widgets/sendContext";

declare const window: Window & {
  onyx: {
    theme: WidgetTheme;
    onThemeChange(callback: (theme: WidgetTheme) => void): void;
    sendPrompt(text: string): void;
  };
  drawDiagram: typeof drawDiagram;
};

class Boundary extends Component<{ onError: () => void; children: ReactNode }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch() {
    this.props.onError();
  }
  render() {
    return this.state.failed ? null : this.props.children;
  }
}

// The app shows its own notice when the chat does not take the message.
async function send(text: string) {
  window.onyx.sendPrompt(text);
  return true;
}

/** Draws one closed `dil` card in the mobile app's card frame. */
export function drawDiagram(source: string, onError: () => void) {
  const theme = ({ mode }: WidgetTheme) =>
    document.documentElement.classList.toggle("dark", mode === "dark");
  theme(window.onyx.theme);
  window.onyx.onThemeChange(theme);
  const container = document.createElement("div");
  document.body.appendChild(container);
  createRoot(container).render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <TooltipProvider>
        <Boundary onError={onError}>
          <WidgetSendContext.Provider value={send}>
            <DilState.Provider value={new Map()}>
              <DilAnswer
                source={source}
                open={false}
                streaming={false}
                offset={0}
              />
            </DilState.Provider>
          </WidgetSendContext.Provider>
        </Boundary>
      </TooltipProvider>
    </NextIntlClientProvider>
  );
}

window.drawDiagram = drawDiagram;
