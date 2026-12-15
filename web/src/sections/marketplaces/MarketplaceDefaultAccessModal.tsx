"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, InputSingleSelect, Modal } from "@opal/components";
import { InputVertical, toast } from "@opal/layouts";
import { SvgUsers } from "@opal/icons";
import { fetchErrorDetail } from "@/lib/fetcher";
import { usePolicyOptions, useRefreshPluginLists } from "@/lib/skills/hooks";
import type { SkillInstallationPolicy } from "@/lib/skills/types";

interface MarketplaceDefaultAccessModalProps<
  TPolicy extends SkillInstallationPolicy,
> {
  /** The marketplace's shown name. */
  name: string;
  /** Null for a marketplace with no default yet. */
  value: TPolicy | null;
  /** The levels that the marketplace takes. The first is the level of a
   * marketplace with no default yet. */
  levels: readonly [TPolicy, ...TPolicy[]];
  save: (policy: TPolicy) => Promise<void>;
  onClose: () => void;
  onSaved: () => void;
}

/** Sets the default access of a company marketplace or of the Organization
 * library. */
export default function MarketplaceDefaultAccessModal<
  TPolicy extends SkillInstallationPolicy,
>({
  name,
  value,
  levels,
  save,
  onClose,
  onSaved,
}: MarketplaceDefaultAccessModalProps<TPolicy>) {
  const t = useTranslations("plugins.marketplaces.defaultAccess");
  const options = usePolicyOptions({ levels });
  const refreshSkillLists = useRefreshPluginLists();
  const [policy, setPolicy] = useState<TPolicy>(value ?? levels[0]);
  const [busy, setBusy] = useState(false);

  async function submit() {
    setBusy(true);
    try {
      await save(policy);
      refreshSkillLists();
      toast.success(t("saved"));
      onSaved();
    } catch (caught) {
      toast.error(fetchErrorDetail(caught) ?? t("failed"));
      setBusy(false);
    }
  }

  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && !busy && onClose()}>
      <Modal.Content width="sm">
        <Modal.Header
          icon={SvgUsers}
          title={t("title")}
          description={t("description", { name })}
          onClose={busy ? undefined : onClose}
        />
        <Modal.Body padding={2}>
          <InputVertical title={t("title")}>
            <InputSingleSelect
              placeholder={t("title")}
              value={policy}
              defaultOption={levels[0]}
              disabled={busy}
              options={options}
              onValueChange={(chosen) => {
                const level = levels.find((option) => option === chosen);
                if (level !== undefined) setPolicy(level);
              }}
            />
          </InputVertical>
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" disabled={busy} onClick={onClose}>
            {t("cancel")}
          </Button>
          <Button
            disabled={busy || policy === value}
            onClick={() => void submit()}
          >
            {t("save")}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
