import { type ComponentProps, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { CodePanel, Text } from "@opal/components";
import { STEP_ICONS } from "@/lib/timeline/icons";
import {
  ExecCommandStart,
  ExecEnd,
  ExecToolPacket,
  PacketType,
  WriteStdinStart,
} from "@/app/app/services/streamingModels";
import { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { stripAnsi } from "@/lib/sandbox/ansi";
import { terminalOutputNodes } from "@/lib/sandbox/TerminalOutput";
import {
  didExecFail,
  isExpectedInterrupt,
  isInterruptInput,
} from "@/lib/timeline/chat/transformers";
import { commandProgramName } from "@/lib/timeline/chat/commandProgramName";
import { CommandBody } from "@/lib/timeline/components/bodies/CommandBody";
import {
  SandboxCallContent,
  SandboxCallError,
} from "@/lib/timeline/chat/renderers/sandbox/sandboxCall";
import { useSandboxCallStatus } from "@/lib/sandbox/hooks";

// Escapes for whitespace and DEL; other control characters show in caret
// notation, so "\u0003" (Ctrl-C) reads as ^C.
const ESCAPED_CONTROL_CHARS = new Map([
  ["\n", "\\n"],
  ["\r", "\\r"],
  ["\t", "\\t"],
  ["\u007f", "^?"],
]);

type ExecToolRendererProps = ComponentProps<
  MessageRenderer<ExecToolPacket, {}>
>;

/** One exec_command or write_stdin call: what it ran or sent, its output, and how it ended. */
export function ExecToolRenderer({
  packets,
  onComplete,
  renderType,
  stopPacketSeen,
  children,
}: ExecToolRendererProps) {
  const t = useTranslations("chat.messages.timeline");
  const { start, liveOutput, end } = useMemo(() => {
    let start: ExecCommandStart | WriteStdinStart | null = null;
    // Live output deltas: a preview until exec_end's output replaces it
    let liveOutput = "";
    let end: ExecEnd | null = null;
    for (const { obj } of packets) {
      if (
        obj.type === PacketType.EXEC_COMMAND_START ||
        obj.type === PacketType.WRITE_STDIN_START
      ) {
        start = obj;
      } else if (obj.type === PacketType.EXEC_OUTPUT_DELTA) {
        liveOutput += obj.text;
      } else if (obj.type === PacketType.EXEC_END) {
        end = obj;
      }
    }
    return { start, liveOutput, end };
  }, [packets]);
  const { isComplete, error, stopped } = useSandboxCallStatus(
    packets,
    end,
    stopPacketSeen,
    onComplete
  );
  const rawOutput = end === null ? liveOutput : (end.output ?? "");
  const output = useMemo(() => stripAnsi(rawOutput), [rawOutput]);
  const coloredOutput = useMemo(
    () => terminalOutputNodes(rawOutput),
    [rawOutput]
  );

  // A call replayed from history starts at the top of its output.
  const [followOutput] = useState(!isComplete);

  if (start === null) {
    return children([{ icon: null, status: null, content: <></> }]);
  }

  const sentInterrupt =
    start.type === PacketType.WRITE_STDIN_START &&
    isInterruptInput(start.chars);
  const commandFailed = end !== null && didExecFail(end, sentInterrupt);
  const phase = !isComplete
    ? "running"
    : error !== null || commandFailed
      ? "failed"
      : end?.completion === "canceled"
        ? "canceled"
        : "done";
  // A process that ran and failed names how it ended.
  const processFailed = commandFailed && error === null;
  const completionInTitle =
    processFailed &&
    (end?.completion === "deadline_exceeded" || end?.completion === "signaled");
  const program =
    start.type === PacketType.EXEC_COMMAND_START
      ? commandProgramName(start.cmd.trim())
      : null;
  // A command still running at its exec_end has only started
  const execPhase = phase === "done" && end?.session_id ? "started" : phase;
  const interrupted = isExpectedInterrupt(end, sentInterrupt);
  // The exit code of a failed process, when the title is the place for it.
  const titleExitCode =
    processFailed && !completionInTitle ? (end?.exit_code ?? null) : null;
  const status = stopped
    ? t("sandbox.stopped.status")
    : completionInTitle
      ? program === null
        ? t("sandbox.completion.label", {
            completion: end?.completion ?? "exited",
          })
        : t("sandbox.exec.ended.status", {
            completion: end?.completion ?? "exited",
            program,
          })
      : titleExitCode !== null
        ? t("sandbox.exec.exited.status", {
            named: program === null ? "no" : "yes",
            program: program ?? "",
            exitCode: titleExitCode,
          })
        : start.type === PacketType.EXEC_COMMAND_START
          ? program === null
            ? t("sandbox.exec.status", { phase: execPhase })
            : t("sandbox.exec.named.status", { phase: execPhase, program })
          : !start.session_id
            ? // Interrupted or wrong-typed arguments have no session ID
              t("sandbox.stdin.noSession.status", {
                kind: start.chars ? "send" : "check",
                phase,
              })
            : interrupted
              ? t("sandbox.stdin.interrupt.status", {
                  sessionId: start.session_id,
                })
              : sentInterrupt
                ? // The process may handle Ctrl+C and keep running
                  t("sandbox.stdin.ctrlC.status", {
                    phase,
                    sessionId: start.session_id,
                  })
                : t("sandbox.stdin.status", {
                    kind: start.chars ? "send" : "check",
                    phase,
                    sessionId: start.session_id,
                  });

  // The output shares the command's panel: it streams into the output band,
  // which waits with a loading shimmer until the first output arrives. A
  // finished command with no output says so, and its exit code closes the
  // panel.
  const panelOutput =
    (output ? coloredOutput : "") ||
    (end !== null && error === null && !end.session_id
      ? t("sandbox.noOutput.text")
      : "");
  const outputLoading = !isComplete && !output;
  // Only a failure names its exit code, once: here unless its title does.
  const exitCode =
    titleExitCode === null &&
    end !== null &&
    end.exit_code !== null &&
    end.exit_code !== 0 &&
    !interrupted
      ? t("sandbox.exitCode.label", { exitCode: end.exit_code })
      : undefined;

  const content = (
    <SandboxCallContent renderType={renderType}>
      {start.type === PacketType.EXEC_COMMAND_START ? (
        <CommandBody
          command={start.cmd}
          language="bash"
          prompt="$ "
          // Where it ran, when the call names a directory.
          comment={
            start.workdir
              ? t("sandbox.exec.workdir.label", { workdir: start.workdir })
              : undefined
          }
          output={panelOutput}
          outputLoading={outputLoading}
          outputFollow={followOutput}
          emptyLabel=""
          footer={exitCode}
        />
      ) : (
        <CodePanel>
          {start.chars && (
            <CodePanel.Lines
              copyText={start.chars}
              lines={[
                {
                  content: Array.from(
                    start.chars,
                    (char) =>
                      ESCAPED_CONTROL_CHARS.get(char) ??
                      (char.charCodeAt(0) < 0x20
                        ? `^${String.fromCharCode(char.charCodeAt(0) + 0x40)}`
                        : char)
                  ).join(""),
                },
              ]}
            />
          )}
          {panelOutput ? (
            <CodePanel.Output follow={followOutput}>
              {panelOutput}
            </CodePanel.Output>
          ) : (
            outputLoading && <CodePanel.Output loading />
          )}
          {exitCode && <CodePanel.Footer title={exitCode} />}
        </CodePanel>
      )}

      {end?.completion &&
        end.completion !== "exited" &&
        !completionInTitle && (
          // A kill or a time limit fails the step, so it reads as an error.
          <Text
            font="secondary-body"
            color={
              end.completion === "canceled" || interrupted
                ? "status-warning-05"
                : "status-error-05"
            }
          >
            {t("sandbox.completion.label", { completion: end.completion })}
          </Text>
        )}
      {end?.session_id && (
        <Text font="secondary-body" color="text-03">
          {t("sandbox.stillRunning.label", { sessionId: end.session_id })}
        </Text>
      )}
      {end?.truncated && (
        <Text font="secondary-body" color="text-03">
          {t("sandbox.truncated.label")}
        </Text>
      )}
      {error !== null && <SandboxCallError error={error} />}
    </SandboxCallContent>
  );

  return children([
    {
      icon: STEP_ICONS.execute,
      status,
      supportsCollapsible: true,
      // A command shows at once; input to a session waits for its characters,
      // its output or its end.
      content:
        start.type === PacketType.EXEC_COMMAND_START ||
        start.chars ||
        output ||
        end !== null ||
        error !== null
          ? content
          : null,
    },
  ]);
}
