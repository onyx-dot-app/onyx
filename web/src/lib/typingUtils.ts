import { useEventListener } from "@opal/hooks";

type Handler = (event: React.KeyboardEvent) => void;

export function handleKeyPress(
  requestedKey: string,
  callback?: Handler,
  passthrough?: Handler
): Handler {
  return (event) => {
    const func = event.key === requestedKey ? callback : passthrough;
    func?.(event);
  };
}

export function handleEnterPress(
  callback?: Handler,
  passthrough?: Handler
): Handler {
  return handleKeyPress("Enter", callback, passthrough);
}

export function useEscapePress(callback: () => void, enabled?: boolean) {
  useEventListener(
    enabled && typeof document !== "undefined" ? document : null,
    "keydown",
    (event) => {
      if (event.key === "Escape") callback();
    }
  );
}
