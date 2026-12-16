import { createRoot } from "react-dom/client";
import { useRef, useState } from "react";
import ChatScrollContainer, {
  type ChatScrollContainerHandle,
} from "@/lib/chatScroll/components/ChatScrollContainer";

function Fixture() {
  const chat = useRef<ChatScrollContainerHandle>(null);
  const [session, setSession] = useState("first");
  return (
    <>
      <ChatScrollContainer
        ref={chat}
        sessionId={session}
        anchorSelector="#message-1"
        isStreaming
        fadeEdges={false}
      >
        <div id="message-1" style={{ height: 1000 }}>
          <button>First action</button>
        </div>
      </ChatScrollContainer>
      <button onClick={() => chat.current?.scrollToBottom()}>Jump</button>
      <button
        onClick={() => setSession(session === "first" ? "second" : "first")}
      >
        Switch
      </button>
    </>
  );
}
createRoot(document.body).render(<Fixture />);
