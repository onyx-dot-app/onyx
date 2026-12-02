import { fireEvent } from "@testing-library/react-native";
import type { ReactTestInstance } from "react-test-renderer";

type Measure = (
  callback: (
    x: number,
    y: number,
    width: number,
    height: number,
    pageX: number,
    pageY: number,
  ) => void,
) => void;

/*
 * Presses a Popover trigger so that its panel mounts. The panel waits for the primitive to measure
 * the trigger, and the jest native mock's `measure` never calls back, so this gives the trigger's
 * native instance a measure that reports a frame.
 */
export function pressPopoverTrigger(trigger: ReactTestInstance): void {
  let node: ReactTestInstance | null = trigger;
  while (node !== null) {
    const instance = node.instance as { measure?: Measure } | null;
    if (instance && typeof instance.measure === "function") {
      instance.measure = (callback) => callback(0, 0, 40, 24, 0, 0);
      break;
    }
    node = node.parent;
  }
  fireEvent.press(trigger);
}
