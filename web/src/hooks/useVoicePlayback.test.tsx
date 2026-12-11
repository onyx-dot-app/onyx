import { act, renderHook } from "@testing-library/react";
import { useVoicePlayback } from "@/hooks/useVoicePlayback";

const mockStop = jest.fn();
const mockSetManualTTSPlaying = jest.fn();

jest.mock("@/lib/streamingTTS", () => ({
  StreamingTTSPlayer: jest
    .fn()
    .mockImplementation(
      (options?: { onPlayingChange?: (playing: boolean) => void }) => {
        let playing = false;
        return {
          setMuted: jest.fn(),
          speak: jest.fn().mockImplementation(async () => {
            playing = true;
            options?.onPlayingChange?.(true);
          }),
          stop: jest.fn().mockImplementation(() => {
            mockStop();
            if (playing) {
              playing = false;
              options?.onPlayingChange?.(false);
            }
          }),
        };
      }
    ),
}));
jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    setManualTTSPlaying: mockSetManualTTSPlaying,
    isTTSMuted: false,
    registerManualTTSMuteHandler: jest.fn(),
  }),
}));

afterEach(() => jest.clearAllMocks());

test("the audio stops when the button that plays it unmounts", async () => {
  const { result, unmount } = renderHook(() => useVoicePlayback());
  await act(() => result.current.play("Hello"));
  expect(mockStop).not.toHaveBeenCalled();

  unmount();

  expect(mockStop).toHaveBeenCalledTimes(1);
  expect(mockSetManualTTSPlaying).toHaveBeenLastCalledWith(false);
});

test("unmounting an idle button does not clear another button's playback state", () => {
  const { unmount } = renderHook(() => useVoicePlayback());

  unmount();

  expect(mockStop).not.toHaveBeenCalled();
  expect(mockSetManualTTSPlaying).not.toHaveBeenCalled();
});
