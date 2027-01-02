import { Component, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { NextIntlClientProvider } from "next-intl";
import { TooltipProvider } from "@radix-ui/react-tooltip";
import type { WidgetTheme } from "@onyx-ai/shared/widgets";
import messages from "@/i18n/messages/en.json";
import { DilAnswer } from "@/lib/answerText/interactive/DilAnswer";
import {
  AnswerQuestion,
  DilState,
  SaveCsv,
  type DilMemory,
} from "@/lib/answerText/interactive/state";
import { WidgetSendContext } from "@/lib/widgets/sendContext";

declare const window: Window & {
  onyx: {
    theme: WidgetTheme;
    onThemeChange(callback: (theme: WidgetTheme) => void): void;
    sendPrompt(text: string): void;
  };
  drawDiagram: typeof drawDiagram;
};

/** What the app's document and bridge give to a card. */
interface CardHost {
  /** The message that the card answers. */
  question?: string;
  /** What `save` last got, in this frame or in an earlier one. */
  state?: string;
  save(state: string): void;
  saveCsv(name: string, csv: string): void;
}

// The app shows a card in two frames, in the answer and in full screen.
function sharedMemory({ state, save }: CardHost): DilMemory {
  let values: ReturnType<DilMemory["get"]> = state
    ? new Map(JSON.parse(state))
    : undefined;
  return {
    get: () => values,
    set(_, next) {
      values = next;
      save(JSON.stringify([...next]));
    },
  };
}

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
export function drawDiagram(
  source: string,
  onError: () => void,
  host: CardHost
) {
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
            <SaveCsv.Provider value={host.saveCsv}>
              <AnswerQuestion.Provider value={host.question ?? ""}>
                <DilState.Provider value={sharedMemory(host)}>
                  <DilAnswer
                    source={source}
                    open={false}
                    streaming={false}
                    offset={0}
                    onFailure={onError}
                  />
                </DilState.Provider>
              </AnswerQuestion.Provider>
            </SaveCsv.Provider>
          </WidgetSendContext.Provider>
        </Boundary>
      </TooltipProvider>
    </NextIntlClientProvider>
  );
}

window.drawDiagram = drawDiagram;
