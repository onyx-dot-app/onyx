import {
  SvgActions,
  SvgAlertCircle,
  SvgBookOpen,
  SvgCheckCircle,
  SvgBrain,
  SvgCpu,
  SvgEdit,
  SvgFileText,
  SvgGlobe,
  SvgImage,
  SvgLoader,
  SvgMessageCircle,
  SvgSearch,
  SvgStop,
  SvgTerminal,
  SvgTextLines,
} from "@opal/icons";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { cn } from "@opal/utils";

function SpinningLoader({ className, ...props }: IconProps) {
  return <SvgLoader {...props} className={cn(className, "animate-spin")} />;
}

/** The rail's step icons, one per kind of step. */
export const STEP_ICONS = {
  thinking: SvgBrain,
  execute: SvgTerminal,
  search: SvgSearch,
  webSearch: SvgGlobe,
  fetch: SvgGlobe,
  edit: SvgEdit,
  read: SvgFileText,
  tool: SvgActions,
  image: SvgImage,
  agent: SvgCpu,
  skill: SvgBookOpen,
  skillList: SvgTextLines,
  /** An approval or a question that waited for the user. */
  request: SvgMessageCircle,
  done: SvgCheckCircle,
  /** Replaces the kind's icon while the step runs. */
  running: SpinningLoader,
  /** Replaces the kind's icon when the step failed. */
  failed: SvgAlertCircle,
  /** Replaces the kind's icon when the user stopped the step. */
  stopped: SvgStop,
} as const satisfies Record<string, IconFunctionComponent>;
