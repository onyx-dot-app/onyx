"use client";

import { useTranslations } from "next-intl";
import { Button, Modal } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgBlocks } from "@opal/icons";
import { usePluginDetail } from "@/lib/plugins/hooks";
import { useRefreshPluginLists } from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import PluginNeedList from "@/sections/plugins/PluginNeedList";

interface PluginTurnOnModalProps {
  plugin: Skill;
  onClose: () => void;
}

export default function PluginTurnOnModal({
  plugin,
  onClose,
}: PluginTurnOnModalProps) {
  const t = useTranslations("plugins.turnOn");
  const refreshLists = useRefreshPluginLists();
  const detail = usePluginDetail(plugin.id, plugin);
  // The apps that were not connected at install stay listed while the
  // member connects them.
  const notConnected = new Set(
    (plugin.plugin?.needs ?? [])
      .filter((need) => need.state !== "connected")
      .map((need) => need.name)
  );
  const needs = (detail.data?.plugin?.needs ?? []).filter((need) =>
    notConnected.has(need.name)
  );

  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && onClose()}>
      <Modal.Content width="md" maxHeight="85dvh">
        <Modal.Header
          icon={SvgBlocks}
          title={t("title", { name: plugin.name })}
          description={t("note", { name: plugin.name })}
          onClose={onClose}
        />
        <Modal.Body>
          <Section gap={2} alignItems="stretch" height="auto">
            <PluginNeedList
              needs={needs}
              interactive
              onChanged={() => {
                void detail.refresh();
                refreshLists();
              }}
            />
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <Button onClick={onClose}>{t("done")}</Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
