import { createContext } from "react";
import type { Scalar } from "@onyx-ai/dil/expressions";

export const AnswerQuestion = createContext("");
// A late footnote can merge Markdown blocks and remount their children.
// Use the absolute fence position within this answer as the stable key.
export const BlockOffset = createContext(0);
export type DilMemory = Map<number, Map<string, Scalar>>;
export const DilState = createContext<DilMemory | null>(null);
