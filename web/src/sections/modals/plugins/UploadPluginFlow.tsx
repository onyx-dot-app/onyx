"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { useNavigation } from "@opal/navigation";
import { toast } from "@opal/layouts";
import { usePanel } from "@/lib/customize/hooks";
import { newSkillHref, pluginHref } from "@/lib/customize/paths";
import { stageSkillCreationDraft } from "@/lib/skills/creationDraft";
import { useRefreshPluginLists } from "@/lib/skills/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import UploadPluginModal from "@/sections/modals/plugins/UploadPluginModal";

interface UploadPluginFlowProps {
  open: boolean;
  /** Upload a new version of this plugin. */
  pluginId?: string;
  onClose: () => void;
}

/** The plugin upload dialog. After a save it shows the result and opens the
 * plugin page. */
export default function UploadPluginFlow({
  open,
  pluginId,
  onClose,
}: UploadPluginFlowProps) {
  const uploadCopy = useTranslations("plugins.upload");
  const panel = usePanel();
  const navigation = useNavigation();
  const revalidate = useRefreshPluginLists();
  const { mutate } = useSWRConfig();
  return (
    <UploadPluginModal
      open={open}
      pluginId={pluginId}
      onClose={onClose}
      onContinueSkill={(draft) => {
        onClose();
        navigation.go(newSkillHref(stageSkillCreationDraft(draft)));
      }}
      onSaved={(
        { target, plugin, unchanged, name_conflicts },
        needsAttention
      ) => {
        onClose();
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
        } else if (name_conflicts.length > 0) {
          toast.warning(
            uploadCopy(
              target.kind === "new_version" ? "saved.clash" : "saved.off",
              {
                ...values,
                names: name_conflicts.join(", "),
              }
            )
          );
        } else {
          toast.success(
            target.kind === "new_version"
              ? uploadCopy("saved.newVersion", values)
              : uploadCopy("saved.newPlugin", values)
          );
        }
        const tab = needsAttention ? "integrations" : undefined;
        navigation.go(pluginHref(plugin.id, tab, panel));
      }}
    />
  );
}
