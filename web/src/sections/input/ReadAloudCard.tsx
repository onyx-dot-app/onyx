"use client";

import { Presence } from "@opal/components";
import Waveform from "@/components/voice/Waveform";
import { useVoiceMode } from "@/providers/VoiceModeProvider";

/** Read-aloud above the composer's model row, at its full width: the
 *  waveform, mute and stop. Presence plays the entry and the exit. */
export default function ReadAloudCard() {
  const {
    isTTSPlaying,
    isManualTTSPlaying,
    isTTSMuted,
    toggleTTSMute,
    stopReadAloud,
  } = useVoiceMode();
  return (
    <Presence show={isTTSPlaying || isManualTTSPlaying} grow>
      <div className="pb-1.5">
        <Waveform
          variant="speaking"
          isActive
          isMuted={isTTSMuted}
          onMuteToggle={toggleTTSMute}
          onStop={stopReadAloud}
        />
      </div>
    </Presence>
  );
}
