import { act, renderHook } from "@testing-library/react";
import { useVoicePlayback } from "@/hooks/useVoicePlayback";

const mockStop = jest.fn();
const mockSetManualTTSPlaying = jest.fn();

jest.mock("@/lib/streamingTTS", () => ({
  StreamingTTSPlayer: jest.fn().mockImplementation(() => ({
    setMuted: jest.fn(),
    speak: jest.fn().mockResolvedValue(undefined),
    stop: mockStop,
  })),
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
