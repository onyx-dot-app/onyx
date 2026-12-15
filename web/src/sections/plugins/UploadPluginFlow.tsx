"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { useNavigation } from "@opal/navigation";
import { toast } from "@opal/layouts";
import { usePanel } from "@/lib/customize/hooks";
import { newSkillHref, pluginHref } from "@/lib/customize/paths";
import {
  stageSkillCreationDraft,
  type SkillCreationDraft,
} from "@/lib/skills/creationDraft";
import { useRefreshPluginLists } from "@/lib/skills/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { PluginUploadResult } from "@/lib/skills/api";
import type { CreatePageChrome } from "@/sections/customize/CustomizePanel";
import { isCustomSkill } from "@/lib/plugins/directory";
import ComposePluginForm from "@/sections/plugins/ComposePluginForm";
import { UploadPluginForm } from "@/sections/plugins/UploadPluginForm";

interface UploadPluginFlowProps {
  /** Upload a new version of this plugin. */
  pluginId?: string;
  /** Write the files in the editor instead of an upload: a plugin from the
   * starter files, or a version of `pluginId` from the files of `versionId`. */
  editor?: { kind: "create" } | { kind: "edit"; versionId: string };
  onClose: () => void;
  page: CreatePageChrome;
}

/** The plugin upload page, or the file editor. After a save it shows the
 * result and opens the plugin page. */
export default function UploadPluginFlow({
  pluginId,
  editor,
  onClose,
  page,
}: UploadPluginFlowProps) {
  const uploadCopy = useTranslations("plugins.upload");
  const panel = usePanel();
  const navigation = useNavigation();
  const revalidate = useRefreshPluginLists();
  const { mutate } = useSWRConfig();
  const handlers = {
    onClose,
    page,
    onContinueSkill: (draft: SkillCreationDraft) => {
      navigation.go(newSkillHref(stageSkillCreationDraft(draft), panel), {
        replace: true,
      });
    },
    onSaved: (
      { target, plugin, unchanged }: PluginUploadResult,
      needsAttention: boolean
    ) => {
      revalidate();
      // The plugin page can be open already, and the navigation below then
      // keeps it, so refresh its detail and versions here.
      void mutate(SWR_KEYS.userSkill(plugin.id));
      void mutate(SWR_KEYS.pluginVersions(plugin.id));
      const values = {
        name: target.plugin_name,
        version: target.version_number,
      };
      const published = isCustomSkill(plugin)
        ? plugin.published_version_number
        : null;
      if (unchanged) {
        toast.info(uploadCopy("saved.unchanged", values));
      } else if (target.kind === "new_plugin") {
        toast.success(uploadCopy("saved.newPlugin", values));
      } else if (published !== null && target.version_number > published) {
        // The organization runs the published version until a publish.
        toast.info(
          uploadCopy("saved.newVersionUnpublished", { ...values, published })
        );
      } else {
        toast.success(uploadCopy("saved.newVersion", values));
      }
      const tab = needsAttention ? "integrations" : undefined;
      // Replace the upload page, so Back does not open it again.
      navigation.go(pluginHref(plugin.id, tab, panel), { replace: true });
    },
  };
  if (!editor) return <UploadPluginForm pluginId={pluginId} {...handlers} />;
  return (
    <ComposePluginForm
      editing={
        pluginId && editor.kind === "edit"
          ? { pluginId, versionId: editor.versionId }
          : undefined
      }
      {...handlers}
    />
  );
}
