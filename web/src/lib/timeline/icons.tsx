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
  SvgMessageCircle,
  SvgSearch,
  SvgStop,
  SvgTerminal,
  SvgTextLines,
} from "@opal/icons";
import { OnyxLoader } from "@opal/components";
import type { IconFunctionComponent, IconProps } from "@opal/types";

// The loader is sized in pixels, not by class: 16 fills the rail's icon box.
function RunningMark({ size = 16 }: IconProps) {
  return <OnyxLoader size={size} color="inherit" />;
}

// Red on its own: a failed step's row keeps the default colours. The colour
// is inline because the row's icon box sets the glyph's colour by class.
function FailedMark({ style, ...props }: IconProps) {
  return (
    <SvgAlertCircle
      {...props}
      style={{ ...style, color: "var(--status-error-05)" }}
    />
  );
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
  memory: SvgBrain,
  /** An approval or a question that waited for the user. */
  request: SvgMessageCircle,
  done: SvgCheckCircle,
  /** Replaces the kind's icon while the step runs. */
  running: RunningMark,
  /** Replaces the kind's icon when the step failed. */
  failed: FailedMark,
  /** Replaces the kind's icon when the user stopped the step. */
  stopped: SvgStop,
} as const satisfies Record<string, IconFunctionComponent>;
