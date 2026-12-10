/** @jest-environment jsdom */

import { HTTPStreamingTTSPlayer } from "@/lib/streamingTTS";

describe("HTTPStreamingTTSPlayer", () => {
  const originalAudio = globalThis.Audio;
  const originalMediaSource = window.MediaSource;
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.Audio = originalAudio;
    Object.defineProperty(window, "MediaSource", {
      value: originalMediaSource,
      writable: true,
      configurable: true,
    });
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    globalThis.fetch = originalFetch;
    jest.restoreAllMocks();
  });

  test("stop after playback ends detaches audio handlers before clearing src", async () => {
    let currentSrc = "";
    const audioInstance = {
      muted: false,
      onplay: null as (() => void) | null,
      onended: null as (() => void) | null,
      onerror: null as (() => void) | null,
      pause: jest.fn(),
      play: jest.fn().mockResolvedValue(undefined),
      get src() {
        return currentSrc;
      },
      set src(value: string) {
        currentSrc = value;
        if (value === "") {
          audioInstance.onerror?.();
        }
      },
    };

    class FakeMediaSource {
      static isTypeSupported = () => true;
      readyState = "open";
      onsourceopen: (() => void) | null = null;
      onsourceclose: (() => void) | null = null;
      addSourceBuffer = jest.fn(() => ({
        mode: "segments",
        updating: false,
        onupdateend: null as (() => void) | null,
        appendBuffer: jest.fn(),
      }));
      removeSourceBuffer = jest.fn();
      endOfStream = jest.fn();

      constructor() {
        queueMicrotask(() => this.onsourceopen?.());
      }
    }

    globalThis.Audio = jest.fn(() => audioInstance) as unknown as typeof Audio;
    Object.defineProperty(window, "MediaSource", {
      value: FakeMediaSource,
      writable: true,
      configurable: true,
    });
    URL.createObjectURL = jest.fn(() => "blob:fake-audio");
    URL.revokeObjectURL = jest.fn();
    globalThis.fetch = jest.fn().mockResolvedValue({
      ok: true,
      body: {
        getReader: () => ({
          read: jest.fn().mockResolvedValue({ done: true, value: undefined }),
        }),
      },
    }) as unknown as typeof fetch;

    const onPlayingChange = jest.fn();
    const onError = jest.fn();
    const player = new HTTPStreamingTTSPlayer({ onPlayingChange, onError });

    await player.speak("Hello");

    audioInstance.onplay?.();
    audioInstance.onended?.();
    onPlayingChange.mockClear();
    onError.mockClear();

    player.stop();

    expect(onPlayingChange).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
  });
});
