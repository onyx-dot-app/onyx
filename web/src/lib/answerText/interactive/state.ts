import { createContext } from "react";
import type { Scalar } from "@onyx-ai/dil/expressions";
import { downloadFile } from "@/lib/download";

export const AnswerQuestion = createContext("");
// A late footnote can merge Markdown blocks and remount their children.
// Use the absolute fence position within this answer as the stable key.
export const BlockOffset = createContext(0);
export interface DilMemory {
  get(position: number): Map<string, Scalar> | undefined;
  set(position: number, state: Map<string, Scalar>): void;
}
export const DilState = createContext<DilMemory | null>(null);
/** Saves a chart's data. The mobile card frame gives it to the app. */
export const SaveCsv = createContext((name: string, csv: string) =>
  downloadFile(name, { content: csv, mimeType: "text/csv;charset=utf-8" })
);
