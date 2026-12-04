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
import { useNameInUseCopy, useRefreshPluginLists } from "@/lib/skills/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { PluginUploadResult } from "@/lib/skills/api";
import type { CreatePageChrome } from "@/sections/customize/CustomizePanel";
import { UploadPluginForm } from "@/sections/plugins/UploadPluginForm";

interface UploadPluginFlowProps {
  /** Upload a new version of this plugin. */
  pluginId?: string;
  onClose: () => void;
  page: CreatePageChrome;
}

/** The plugin upload page. After a save it shows the result and opens the
 * plugin page. */
export default function UploadPluginFlow({
  pluginId,
  onClose,
  page,
}: UploadPluginFlowProps) {
  const uploadCopy = useTranslations("plugins.upload");
  const panel = usePanel();
  const navigation = useNavigation();
  const revalidate = useRefreshPluginLists();
  const nameInUseCopy = useNameInUseCopy();
  const { mutate } = useSWRConfig();
  return (
    <UploadPluginForm
      pluginId={pluginId}
      onClose={onClose}
      page={page}
      onContinueSkill={(draft: SkillCreationDraft) => {
        navigation.go(newSkillHref(stageSkillCreationDraft(draft), panel), {
          replace: true,
        });
      }}
      onSaved={(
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
        if (unchanged) {
          toast.info(uploadCopy("saved.unchanged", values));
        } else if (plugin.name_in_use) {
          toast.warning(nameInUseCopy(plugin.name_in_use));
        } else {
          toast.success(
            target.kind === "new_version"
              ? uploadCopy("saved.newVersion", values)
              : uploadCopy("saved.newPlugin", values)
          );
        }
        const tab = needsAttention ? "integrations" : undefined;
        // Replace the upload page, so Back does not open it again.
        navigation.go(pluginHref(plugin.id, tab, panel), { replace: true });
      }}
    />
  );
}
