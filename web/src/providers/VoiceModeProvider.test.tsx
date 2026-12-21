import { act, renderHook } from "@testing-library/react";
import { useVoicePlayback } from "@/hooks/useVoicePlayback";
import { useVoiceMode, VoiceModeProvider } from "@/providers/VoiceModeProvider";

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: null }),
}));
jest.mock("@/hooks/useVoiceStatus", () => ({
  useVoiceStatus: () => ({ ttsEnabled: true }),
}));

const mockSpeak = jest.fn();
let mockPlayingChange: (playing: boolean) => void;
jest.mock("@/lib/streamingTTS", () => ({
  StreamingTTSPlayer: jest
    .fn()
    .mockImplementation(
      ({
        onPlayingChange,
      }: {
        onPlayingChange: (playing: boolean) => void;
      }) => {
        mockPlayingChange = onPlayingChange;
        return { speak: mockSpeak, stop: jest.fn(), setMuted: jest.fn() };
      }
    ),
}));

function useManualSpeech() {
  return { voice: useVoiceMode(), button: useVoicePlayback() };
}

test("manual speech stays pending through buffering and clears when playback ends", async () => {
  const { result } = renderHook(useManualSpeech, {
    wrapper: VoiceModeProvider,
  });
  await act(() => result.current.button.play("Hello"));
  expect(result.current.button.isLoading).toBe(true);
  expect(result.current.voice.isManualTTSLoading).toBe(true);
  expect(result.current.voice.isManualTTSPlaying).toBe(false);

  act(() => mockPlayingChange(true));
  expect(result.current.voice.isManualTTSLoading).toBe(false);
  expect(result.current.voice.isManualTTSPlaying).toBe(true);

  act(() => mockPlayingChange(false));
  expect(result.current.voice.isManualTTSLoading).toBe(false);
  expect(result.current.voice.isManualTTSPlaying).toBe(false);
});

test("stopping a pending manual request clears it and a late failure cannot clear its replacement", async () => {
  const { result } = renderHook(useManualSpeech, {
    wrapper: VoiceModeProvider,
  });
  const first = Promise.withResolvers<void>();
  mockSpeak.mockReturnValueOnce(first.promise);
  let request: Promise<void>;
  act(() => {
    request = result.current.button.play("First");
  });
  expect(result.current.voice.isManualTTSLoading).toBe(true);
  act(() => result.current.voice.stopReadAloud());
  expect(result.current.voice.isManualTTSLoading).toBe(false);
  await act(() => result.current.button.play("Second"));
  await act(async () => {
    first.reject(new Error("First request failed"));
    await request;
  });
  expect(result.current.voice.isManualTTSLoading).toBe(true);
  act(() => result.current.button.stop());
  expect(result.current.voice.isManualTTSLoading).toBe(false);
});

test("a failed manual read-aloud no longer blocks replay", async () => {
  const { result } = renderHook(useManualSpeech, {
    wrapper: VoiceModeProvider,
  });
  mockSpeak.mockRejectedValueOnce(new Error("Speech unavailable"));
  await act(() => result.current.button.play("Hello"));
  expect(result.current.button.error).toBe("Speech unavailable");
  expect(result.current.voice.isManualTTSLoading).toBe(false);
  expect(result.current.voice.isManualTTSPlaying).toBe(false);
});
