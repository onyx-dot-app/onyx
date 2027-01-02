import {
  SvgActions,
  SvgAlertCircle,
  SvgAlertTriangle,
  SvgBook,
  SvgBookOpen,
  SvgCheckCircle,
  SvgCircle,
  SvgCpu,
  SvgEdit,
  SvgFileText,
  SvgGlobe,
  SvgImage,
  SvgMessageCircle,
  SvgPlug,
  SvgSearch,
  SvgStop,
  SvgTerminal,
  SvgTextLines,
  SvgUnplug,
} from "@opal/icons";
import { OnyxLoader } from "@opal/components";
import type { IconFunctionComponent, IconProps } from "@opal/types";

// A thinking step's mark: a plain 0.5rem circle with a 1px line inside the
// 1rem icon box, muted below the other step icons. The colour is inline
// because the row's icon box sets the glyph's colour by class.
function ThinkingMark({ style, ...props }: IconProps) {
  return (
    <SvgCircle
      viewBox="-4 -4 24 24"
      {...props}
      style={{ ...style, color: "var(--text-01)" }}
    />
  );
}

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

// A step whose approval request the user rejected: a warning, in red. The
// colour is inline for the same reason as FailedMark's.
function RejectedMark({ style, ...props }: IconProps) {
  return (
    <SvgAlertTriangle
      {...props}
      style={{ ...style, color: "var(--status-error-05)" }}
    />
  );
}

/** The rail's step icons, one per kind of step. */
export const STEP_ICONS = {
  thinking: ThinkingMark,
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
  memory: SvgBook,
  /** An app that the user connected from a connect card. */
  connect: SvgPlug,
  /** An app that the user chose not to connect. */
  notConnected: SvgUnplug,
  /** An approval or a question that waited for the user. */
  request: SvgMessageCircle,
  done: SvgCheckCircle,
  /** Replaces the kind's icon while the step runs. */
  running: RunningMark,
  /** Replaces the kind's icon when the step failed. */
  failed: FailedMark,
  /** Replaces the kind's icon when the user stopped the step. */
  stopped: SvgStop,
  /** Replaces the kind's icon when the user rejected the step's approval. */
  rejected: RejectedMark,
} as const satisfies Record<string, IconFunctionComponent>;
