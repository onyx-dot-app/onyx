/**
 * The loudness of the read-aloud audio, for the live waveform.
 *
 * An `<audio>` element that goes through an `AudioContext` plays only while
 * that context runs, and a browser starts a context only after a click or a
 * key press. So the context starts on the first one (`primeLevelMeter`), and
 * `meterAudio` taps an element only while the context runs. An element that
 * it does not tap plays as before, and the waveform falls back to its
 * animation.
 */

let context: AudioContext | null = null;
let analyser: AnalyserNode | null = null;
let samples: Float32Array<ArrayBuffer> | null = null;
let tapped = 0;
let primed = false;

/** Starts the shared context on the first click or key press. */
export function primeLevelMeter(): void {
  if (primed || typeof window === "undefined") return;
  primed = true;
  const start = () => {
    try {
      context ??= new AudioContext();
      analyser ??= Object.assign(context.createAnalyser(), { fftSize: 1024 });
      analyser.connect(context.destination);
      samples = new Float32Array(analyser.fftSize);
      void context.resume();
    } catch {
      // No Web Audio: the waveform keeps its animation.
    }
    window.removeEventListener("pointerdown", start, true);
    window.removeEventListener("keydown", start, true);
  };
  window.addEventListener("pointerdown", start, true);
  window.addEventListener("keydown", start, true);
}

/**
 * Taps an element's audio, while the shared context runs. Returns the
 * release; call it when the element stops.
 */
export function meterAudio(element: HTMLAudioElement): () => void {
  if (context?.state !== "running" || analyser === null) return () => {};
  let source: MediaElementAudioSourceNode;
  try {
    source = context.createMediaElementSource(element);
  } catch {
    return () => {};
  }
  source.connect(analyser);
  tapped += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    tapped -= 1;
    source.disconnect();
  };
}

/**
 * The tapped audio's loudness now, 0 to 1, scaled as the microphone's level
 * is. `null` when no audio is tapped.
 */
export function readLevel(): number | null {
  if (tapped === 0 || analyser === null || samples === null) return null;
  analyser.getFloatTimeDomainData(samples);
  let sum = 0;
  for (const sample of samples) sum += sample * sample;
  return Math.min(1, Math.sqrt(sum / samples.length) * 5);
}
