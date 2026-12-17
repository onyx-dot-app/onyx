import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Button, Text } from "@opal/components";
import { SvgFolderPlus, SvgTrash } from "@opal/icons";
import { useProjects } from "@/lib/projects/hooks";
import type { Project } from "@/lib/projects/types";
import {
  createProject,
  deleteProject,
  getProjectDetails,
} from "@/lib/projects/svc";

const names = ["[Dev] Roadmap", "[Dev] Research", "[Dev] Launch"];

function marker(project: Project) {
  return `dev-project:${project.user_id}:${project.id}:${project.created_at}`;
}

function isSample(project: Project) {
  return (
    names.includes(project.name) &&
    localStorage.getItem(marker(project)) === project.name
  );
}

export function SampleProjects() {
  const { projects, refreshProjects, isLoading, error } = useProjects();
  const t = useTranslations("devMode");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [tracked, setTracked] = useState<Project[]>([]);

  useEffect(() => {
    if (!isLoading && !error) setTracked(projects.filter(isSample));
  }, [projects, isLoading, error]);

  async function update() {
    setBusy(true);
    setFailed(false);
    try {
      if (tracked.length) {
        for (const { id } of tracked) {
          const { project, files } = await getProjectDetails(id);
          if (
            !isSample(project) ||
            project.instructions ||
            project.description ||
            project.chat_sessions.length ||
            !files ||
            files.length
          ) {
            setFailed(true);
            continue;
          }
          await deleteProject(id);
          localStorage.removeItem(marker(project));
        }
      } else {
        for (const name of names) {
          const project = await createProject(name);
          localStorage.setItem(marker(project), project.name);
        }
      }
    } catch {
      setFailed(true);
    } finally {
      await refreshProjects();
      setBusy(false);
    }
  }
  return (
    <Section
      height="fit"
      alignItems="stretch"
      gap={2}
      padding={[3, 0, 0, 0]}
      className="border-t border-border-01"
    >
      <Button
        width="full"
        size="md"
        prominence="secondary"
        icon={tracked.length ? SvgTrash : SvgFolderPlus}
        disabled={busy || isLoading || !!error}
        onClick={update}
      >
        {tracked.length ? t("clear") : t("seed")}
      </Button>
      {(failed || error) && (
        <Text as="p" font="secondary-body">
          {t("failed")}
        </Text>
      )}
    </Section>
  );
}
