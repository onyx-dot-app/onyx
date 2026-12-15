"use client";

import { useTranslations } from "next-intl";
import { Button, Dropdown, type DropdownMenuItem } from "@opal/components";
import { SvgEdit, SvgPlus, SvgUploadCloud } from "@opal/icons";
import { SvgGitHub } from "@opal/logos";
import { useNavigation } from "@opal/navigation";
import { newSkillHref, uploadSkillHref } from "@/lib/customize/paths";

type AddSkillMenuProps =
  | { upload?: "skill" }
  | {
      upload: "plugin";
      onUploadPlugin: () => void;
      onCreatePlugin: () => void;
      onAddMarketplace: () => void;
    };

export default function AddSkillMenu(props: AddSkillMenuProps) {
  const t = useTranslations("customize.skills.add");
  const navigation = useNavigation();
  const items: DropdownMenuItem[] =
    props.upload === "plugin"
      ? [
          {
            kind: "action",
            id: "upload",
            icon: SvgUploadCloud,
            title: t("uploadPlugin"),
            onSelect: props.onUploadPlugin,
          },
          {
            kind: "action",
            id: "create",
            icon: SvgEdit,
            title: t("createPlugin"),
            onSelect: props.onCreatePlugin,
          },
          {
            kind: "action",
            id: "marketplace",
            icon: SvgGitHub,
            title: t("marketplace"),
            onSelect: props.onAddMarketplace,
          },
        ]
      : [
          {
            kind: "action",
            id: "upload",
            icon: SvgUploadCloud,
            title: t("upload"),
            onSelect: () => navigation.go(uploadSkillHref()),
          },
          {
            kind: "action",
            id: "create",
            icon: SvgEdit,
            title: t("create"),
            onSelect: () => navigation.go(newSkillHref()),
          },
        ];

  return (
    <Dropdown align="end" width={60}>
      <Dropdown.Trigger asChild>
        <Button icon={SvgPlus}>{t("label")}</Button>
      </Dropdown.Trigger>
      <Dropdown.Data label={t("label")} items={items} />
    </Dropdown>
  );
}
