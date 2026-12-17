import { createContext, useContext, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, SidebarTab } from "@opal/components";
import { SvgFolder, SvgFolderPlus, SvgTrash } from "@opal/icons";

const Samples = createContext({
  seeded: false,
  toggle: () => {},
  selected: "",
  select: (_answer: string) => {},
});

export function SampleProjectsProvider({ children }: { children: ReactNode }) {
  const [seeded, setSeeded] = useState(false);
  const [selected, select] = useState("");
  function toggle() {
    select("");
    setSeeded((value) => !value);
  }
  return (
    <Samples.Provider value={{ seeded, toggle, selected, select }}>
      {children}
    </Samples.Provider>
  );
}

export function useSampleProjects() {
  return useContext(Samples);
}

export function SampleProjects() {
  const t = useTranslations("devMode");
  const { seeded, toggle } = useSampleProjects();
  return (
    <Button
      width="full"
      size="md"
      prominence="secondary"
      icon={seeded ? SvgTrash : SvgFolderPlus}
      onClick={toggle}
    >
      {seeded ? t("clear") : t("seed")}
    </Button>
  );
}

// These fixtures stay outside the sortable project list and never receive
// IDs that a drag, rename or delete action could send to the API.
const examples = [
  {
    name: "[Dev] Roadmap",
    answer:
      "## Roadmap\n\n| Milestone | Target |\n| --- | --- |\n| Design review | Monday |\n| Prototype | Wednesday |\n| Release | Friday |",
  },
  {
    name: "[Dev] Research",
    answer:
      "## Interview notes\n\n> I want to compare two drafts without losing my place.\n\n**Next steps**\n\n1. Test side-by-side answers.\n2. Check keyboard navigation.\n3. Collect feedback.",
  },
  {
    name: "[Dev] Launch",
    answer:
      "## Build checklist\n\nRun the checks before publishing.\n\n```sh\nbun run types:check\nbun run build\n```\n\nThen share the release notes with the team.",
  },
];

export function SampleProjectRows() {
  const { seeded, select } = useSampleProjects();
  if (!seeded) return null;
  return (
    <>
      {examples.map(({ name, answer }) => (
        <SidebarTab key={name} icon={SvgFolder} onClick={() => select(answer)}>
          {name}
        </SidebarTab>
      ))}
    </>
  );
}
