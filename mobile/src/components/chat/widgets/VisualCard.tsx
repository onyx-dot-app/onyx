import { useState, useContext, useRef } from "react";
import { Modal, Platform, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Button } from "@/components/ui/button";
import { Text } from "@/components/ui/text";
import SvgExpand from "@/icons/expand";
import SvgX from "@/icons/x";
import { WidgetSendContext } from "./WidgetSendContext";
import { Notice, WidgetFrame, type VisualProps } from "./WidgetFrame";

export function VisualCard(props: VisualProps) {
  const [expanded, setExpanded] = useState(false);
  // The card in the answer and the one in full screen are two documents. A
  // document takes the values when it starts, so the one in the answer starts
  // again after a change in full screen.
  const [cardState, setCardState] = useState<string>();
  const [changed, setChanged] = useState(false);
  const [revision, setRevision] = useState(0);
  const [unavailable, setUnavailable] = useState(false);
  const send = useContext(WidgetSendContext);
  const [delivery, setDelivery] = useState<
    { refused: string } | "uncertain" | null
  >(null);
  const sending = useRef(false);
  async function submit(text: string) {
    if (!send || sending.current) return;
    sending.current = true;
    setDelivery(null);
    try {
      const result = await send(text);
      if (result === "refused") setDelivery({ refused: text });
      if (result === "uncertain") setDelivery("uncertain");
    } catch {
      setDelivery("uncertain");
    } finally {
      sending.current = false;
    }
  }

  const feedback = (
    <>
      {delivery === "uncertain" && (
        <Notice>
          Could not confirm delivery. Check the chat before sending again.
        </Notice>
      )}
      {delivery && delivery !== "uncertain" && (
        <View className="flex-row items-center gap-8">
          <Notice>Could not send.</Notice>
          <Button
            size="sm"
            prominence="tertiary"
            onPress={() => void submit(delivery.refused)}
          >
            Retry
          </Button>
        </View>
      )}
    </>
  );
  function close() {
    setExpanded(false);
    if (changed) setRevision(revision + 1);
    setChanged(false);
  }
  const { status, title, code } = props;
  const fallback = props.onDiagramError ?? (() => setUnavailable(true));
  if (Platform.OS === "web" || unavailable)
    return (
      <View>
        <Text>{title.replace(/_/g, " ")}</Text>
        <Text font="secondary-body" color="text-03">
          Open this chat on the web to see this visual.
        </Text>
        {feedback}
      </View>
    );
  const show = !!code.trim() || status === "streaming";
  return (
    <View>
      {show && (
        <WidgetFrame
          key={`${props.cacheKey}:${revision}`}
          {...props}
          cardState={cardState}
          onCardState={setCardState}
          onUnavailable={fallback}
          onPrompt={send ? submit : undefined}
          zoom={false}
        />
      )}
      <View className="flex-row items-center justify-end gap-8">
        {status === "stopped" && <Notice>Drawing stopped.</Notice>}
        {status === "failed" && <Notice>Could not finish this visual.</Notice>}
        {show && (
          <Button
            icon={SvgExpand}
            accessibilityLabel="Expand"
            size="md"
            prominence="tertiary"
            onPress={() => setExpanded(true)}
          />
        )}
      </View>
      {!expanded && feedback}
      {expanded && (
        <Modal animationType="fade" onRequestClose={close}>
          <SafeAreaView className="flex-1 bg-background-neutral-00">
            <View className="flex-row justify-end">
              <Button
                icon={SvgX}
                accessibilityLabel="Close"
                prominence="tertiary"
                onPress={close}
              />
            </View>
            <WidgetFrame
              {...props}
              cardState={cardState}
              onCardState={(state) => {
                setCardState(state);
                setChanged(true);
              }}
              onUnavailable={fallback}
              onPrompt={send ? submit : undefined}
              zoom
            />
            {feedback}
          </SafeAreaView>
        </Modal>
      )}
    </View>
  );
}
