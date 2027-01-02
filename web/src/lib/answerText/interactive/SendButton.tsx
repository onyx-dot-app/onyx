import { useContext, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { cleanWidgetPrompt } from "@onyx-ai/shared/widgets";
import { WidgetSendContext } from "@/lib/widgets/sendContext";

interface SendButtonProps {
  label: string;
  message: string;
  /** The message is not final: the model still writes the card, or a
   * computation still runs with the user's last change. */
  waits: boolean;
  onSend: () => void;
}

/** Sends a card's message as the user's next message. */
export function SendButton({ label, message, waits, onSend }: SendButtonProps) {
  const t = useTranslations("chat.messages.widget");
  const send = useContext(WidgetSendContext);
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState(false);
  const text = cleanWidgetPrompt(message);
  async function submit() {
    if (!send || !text) return;
    onSend();
    setSending(true);
    setFailed(!(await send(text).catch(() => false)));
    setSending(false);
  }
  return (
    <div className="dil-send">
      <Button
        size="sm"
        disabled={!send || !text || waits || sending}
        onClick={() => void submit()}
      >
        {label}
      </Button>
      {failed && (
        <span role="status">
          <Text font="secondary-body" color="text-03">
            {t("sendFailed")}
          </Text>
        </span>
      )}
    </div>
  );
}
