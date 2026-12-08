import { type ComponentProps, useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { codeSpan, markdown } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { STEP_ICONS } from "@/lib/timeline/icons";
import {
  ApplyPatchEnd,
  ApplyPatchFileChange,
  ApplyPatchStart,
  ApplyPatchToolPacket,
  ChangedSkill,
  FileToolName,
  FileToolProgress,
  PacketType,
} from "@/app/app/services/streamingModels";
import { skillHref } from "@/lib/customize/paths";
import { refreshChangedSkills } from "@/lib/skills/cache";
import { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { SandboxCallContent } from "@/lib/timeline/chat/renderers/sandbox/sandboxCall";
import { CommandBody } from "@/lib/timeline/components/bodies/CommandBody";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { DiffStat } from "@/lib/timeline/components/bodies/DiffStat";
import {
  parseApplyPatch,
  patchTargetCount,
} from "@/lib/timeline/components/bodies/diffLines";
import { useSandboxCallStatus } from "@/lib/sandbox/hooks";

const CHANGE_MARKERS = {
  add: "A",
  update: "M",
  delete: "D",
} satisfies Record<ApplyPatchFileChange["change"], string>;

/** The sandbox file tool whose shape a file tool has: a skill file tool
 *  takes the shape of the sandbox tool of its family. */
function fileToolShape(name: FileToolName): "apply_patch" | "edit" | "write" {
  switch (name) {
    case "skill_apply_patch":
      return "apply_patch";
    case "skill_edit":
      return "edit";
    case "skill_write":
      return "write";
    default:
      return name;
  }
}

function skillChange(skill: ChangedSkill): "created" | "updated" | "unchanged" {
  return skill.created ? "created" : skill.changed ? "updated" : "unchanged";
}

type ApplyPatchToolRendererProps = ComponentProps<
  MessageRenderer<ApplyPatchToolPacket, {}>
>;

/** One file tool call: the files it changed and the patch it applied. A
 *  skill file tool call also names the skills it saved, links to them, and
 *  refreshes the skill lists once it ends. */
export function ApplyPatchToolRenderer({
  packets,
  onComplete,
  renderType,
  stopPacketSeen,
  children,
}: ApplyPatchToolRendererProps) {
  const t = useTranslations("chat.messages.timeline");
  const navigation = useNavigation();
  const { mutate } = useSWRConfig();
  const { start, end, progress } = useMemo(() => {
    let start: ApplyPatchStart | null = null;
    let end: ApplyPatchEnd | null = null;
    let progress: FileToolProgress | null = null;
    for (const { obj } of packets) {
      if (obj.type === PacketType.APPLY_PATCH_START) {
        start = obj;
      } else if (obj.type === PacketType.APPLY_PATCH_END) {
        end = obj;
      } else if (obj.type === PacketType.FILE_TOOL_PROGRESS) {
        progress = obj;
      }
    }
    return { start, end, progress };
  }, [packets]);
  const tRead = useTranslations("chat.toolCards.read");
  const patch = start?.patch ?? "";
  const parsed = useMemo(
    () => (patch === "" ? null : parseApplyPatch(patch)),
    [patch]
  );
  const { isComplete, error, stopped } = useSandboxCallStatus(
    packets,
    end,
    stopPacketSeen,
    onComplete
  );

  // The collapsed view gets one line more than it shows, so it detects the
  // cut, and never lays out the whole patch. That line is never blank: a
  // blank last line would render as nothing and hide the cut.
  // While the model writes the arguments, their progress names the step; the
  // start packet replaces it with the card that replay shows. A call that
  // ends without a start shows only how it ended.
  const liveProgress = start !== null || isComplete ? null : progress;
  const [progressPath] = liveProgress?.paths ?? [];
  const pathCode =
    progressPath === undefined
      ? null
      : codeSpan(stripBidiControls(progressPath));

  const targets = useMemo(() => patchTargetCount(patch), [patch]);
  const [patchFile] =
    parsed?.files.length === 1 && parsed.omittedFiles === 0 && targets <= 1
      ? parsed.files
      : [];
  const failedPath = patchFile?.movedFrom ?? patchFile?.path;
  const [changedFile] = end?.files.length === 1 ? end.files : [];
  const skills = error === null ? (end?.skills ?? []) : [];
  const [changedSkill] = skills.length === 1 ? skills : [];

  // A saved skill shows in the skill lists, the `@` menu and its page.
  const savedSkillIds = skills
    .filter((skill) => skill.changed)
    .map((skill) => skill.id)
    .join(",");
  useEffect(() => {
    if (savedSkillIds)
      void refreshChangedSkills(mutate, savedSkillIds.split(","));
  }, [savedSkillIds, mutate]);

  const status = stopped
    ? t("sandbox.stopped.status")
    : error !== null
      ? failedPath && start !== null
        ? markdown(
            t("sandbox.patch.failed.named.status", {
              tool: fileToolShape(start.tool_name),
              path: codeSpan(stripBidiControls(failedPath)),
            })
          )
        : t("sandbox.patch.failed.status")
      : end !== null
        ? changedSkill
          ? markdown(
              t("sandbox.patch.skill.status", {
                change: skillChange(changedSkill),
                name: codeSpan(stripBidiControls(changedSkill.name)),
              })
            )
          : skills.length > 1
            ? t("sandbox.patch.skills.status", { count: skills.length })
            : changedFile
              ? markdown(
                  t("sandbox.patch.named.status", {
                    change: changedFile.change,
                    path: codeSpan(
                      stripBidiControls(
                        changedFile.move_path ?? changedFile.path
                      )
                    ),
                  })
                )
              : t("sandbox.patch.edited.status", { count: end.files.length })
        : liveProgress === null
          ? t("header.editingFiles.label")
          : fileToolShape(liveProgress.tool_name) === "apply_patch"
            ? t("sandbox.patch.progress.patching.status", {
                count: liveProgress.paths.length,
              })
            : pathCode === null
              ? t("sandbox.patch.progress.unnamed.status", {
                  tool: fileToolShape(liveProgress.tool_name),
                })
              : markdown(
                  t("sandbox.patch.progress.named.status", {
                    tool: fileToolShape(liveProgress.tool_name),
                    path: pathCode,
                  })
                );

  const changedFiles =
    end !== null && error === null
      ? end.files
          .map(
            (file) =>
              `${CHANGE_MARKERS[file.change]} ${stripBidiControls(file.path)}${
                file.move_path !== null
                  ? ` → ${stripBidiControls(file.move_path)}`
                  : ""
              }`
          )
          .join("\n")
      : "";

  // One panel: each file's diff. The output band shows only when it adds
  // something: the error, or the changed files when some have no panel
  // (past the line limit, or a header the preview did not read).
  const showOutput =
    error !== null ||
    !parsed?.files.length ||
    parsed.omittedFiles > 0 ||
    (end !== null && parsed.files.length < end.files.length);
  const content = (
    <SandboxCallContent renderType={renderType}>
      {parsed?.files.map((file, index) => (
        <DiffBody
          key={index}
          title={stripBidiControls(file.path) || t("sandbox.patch.title")}
          copyText={index === 0 ? patch : undefined}
          lines={[
            // The title is the new path, so a cut title keeps where it went
            ...(file.movedFrom !== null
              ? [
                  {
                    type: "header" as const,
                    content: t("sandbox.patch.movedFrom.label", {
                      path: stripBidiControls(file.movedFrom),
                    }),
                  },
                ]
              : []),
            // A delete or an empty new file has no lines; the panel names the
            // operation, which holds before and after the call ends.
            ...(file.change !== "update" && file.lines.length === 0
              ? [
                  {
                    type: "header" as const,
                    content: t("sandbox.patch.noLines.label", {
                      change: file.change,
                    }),
                  },
                ]
              : file.lines),
          ]}
          counts={{ added: file.added, removed: file.removed }}
        />
      ))}
      {parsed !== null && parsed.omittedLines > 0 && (
        <DiffBody
          title={t("sandbox.patch.title")}
          copyText={patch}
          lines={[
            {
              type: "header",
              content: tRead("moreLines.label", {
                count: parsed.omittedLines,
              }),
            },
          ]}
        />
      )}
      {skills.length > 0 && (
        <Section alignItems="stretch" gap={0.5} height="fit">
          {skills.map((skill) => (
            <ContentAction
              key={skill.id}
              font="main-ui-action"
              title={stripBidiControls(skill.name)}
              description={t("sandbox.patch.skillCard.description", {
                change: skillChange(skill),
              })}
              padding={0.5}
              rightChildren={
                <Button
                  prominence="tertiary"
                  size="sm"
                  {...navigation.linkTo(skillHref(skill.id))}
                >
                  {t("sandbox.patch.skillCard.open")}
                </Button>
              }
            />
          ))}
        </Section>
      )}
      {showOutput && (
        <CommandBody
          command=""
          output={changedFiles}
          error={error ?? undefined}
          outputLoading={!isComplete}
          emptyLabel=""
        />
      )}
    </SandboxCallContent>
  );

  return children([
    {
      icon: STEP_ICONS.edit,
      status,
      // The live progress updates in place; only the end of the call swaps
      // the title.
      statusKey: liveProgress === null ? undefined : "progress",
      headerAccessory:
        error === null && !stopped ? (
          <DiffStat added={parsed?.added ?? 0} removed={parsed?.removed ?? 0} />
        ) : undefined,
      supportsCollapsible: true,
      // Nothing to open until the patch, its end or an error arrives; until
      // then the step shows a loading shimmer.
      content: patch || end !== null || error !== null ? content : null,
    },
  ]);
}
