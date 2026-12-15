import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

interface VoiceStatus {
  stt_enabled: boolean;
  tts_enabled: boolean;
}

export function useVoiceStatus() {
  const { data, error, isLoading } = useSWR<VoiceStatus>(
    SWR_KEYS.voiceStatus,
    errorHandlingFetcher,
    // Read again when a page mounts it: an admin can set or clear the voice
    // models in another tab, and a button that kept the old answer would
    // offer a voice that is off.
    { revalidateOnFocus: false, dedupingInterval: 60000 }
  );

  return {
    sttEnabled: data?.stt_enabled ?? false,
    ttsEnabled: data?.tts_enabled ?? false,
    isLoading,
    error,
  };
}
