"use client";

import { useState } from "react";

/**
 * `value`, except that while `holding` it stays at the last value seen
 * outside a hold. A control whose data reloads keeps its look through the
 * gap rather than flashing a placeholder state.
 */
export default function useHeldValue<T>(value: T, holding: boolean): T {
  const [held, setHeld] = useState(value);
  if (!holding && !Object.is(held, value)) setHeld(value);
  return holding ? held : value;
}
