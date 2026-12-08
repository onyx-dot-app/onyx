"use client";

import { SvgUploadCloud } from "@opal/icons";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { usePanel } from "@/lib/customize/hooks";
import { newSkillHref, skillsHref } from "@/lib/customize/paths";
import { stageSkillCreationDraft } from "@/lib/skills/creationDraft";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import { CreateSkillForm } from "@/sections/skills/CreateSkillForm";
import SkillEditorPage from "@/views/SkillEditorPage";

interface SkillCreatePagesProps {
  /** Refreshes the skills list after an upload of several skills. */
  onImported: () => void;
}

/** The create pages of a skills list, opened from `/new`: the editor, or
 * with `?upload=` the upload form, whose Continue opens the editor. */
export default function SkillCreatePages({
  onImported,
}: SkillCreatePagesProps) {
  const skillsCrumb = useListCrumb("skills");
  const navigation = useNavigation();
  const panel = usePanel();
  const searchParams = useSearchParams();
  if (!usePathname().endsWith("/new")) return null;

  if (searchParams.has("upload"))
    return (
      <CreateSkillForm
        onRequestClose={() => navigation.go(skillsHref(panel))}
        onImported={onImported}
        onContinue={(draft) =>
          navigation.go(newSkillHref(stageSkillCreationDraft(draft), panel))
        }
        page={{ trail: [skillsCrumb], icon: SvgUploadCloud }}
      />
    );

  const draftId = searchParams.get("draft") ?? undefined;
  return <SkillEditorPage key={draftId ?? "new"} draftId={draftId} />;
}
