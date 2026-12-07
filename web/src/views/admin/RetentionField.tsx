"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import {
  Button,
  InputSingleSelect,
  InputTypeIn,
  Text,
  useCreateModal,
  type SelectOption,
} from "@opal/components";
import { SvgChevronDown, SvgRevert } from "@opal/icons";
import GenericConfirmModal from "@/sections/modals/GenericConfirmModal";
import { useTierAtLeast, useTierLockedOptions } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";

const RETENTION_PRESET_DAYS = [7, 30, 60, 90, 365] as const;
const MAX_RETENTION_DAYS = 36500;
const CUSTOM_RETENTION_VALUE = "custom";
const FOREVER_RETENTION_VALUE = "forever";

const valueIsCustomRetention = (v: number | null): v is number =>
  v !== null && !RETENTION_PRESET_DAYS.some((days) => days === v);

const isValidCustomRetention = (raw: string): boolean =>
  /^\d+$/.test(raw) &&
  parseInt(raw, 10) > 0 &&
  parseInt(raw, 10) <= MAX_RETENTION_DAYS;

const isRetentionReduction = (
  current: number | null,
  next: number | null
): boolean => {
  if (next === null) return false;
  if (current === null) return true;
  return next < current;
};

interface RetentionFieldProps {
  value: number | null;
  disabled?: boolean;
  onSave: (value: number | null) => void;
}

export default function RetentionField({
  value,
  disabled = false,
  onSave,
}: RetentionFieldProps) {
  const t = useTranslations("admin.security.adminControls");
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const lockForEnterprise = useTierLockedOptions(Tier.ENTERPRISE);
  const tInputSelect = useTranslations("common.inputSelect");
  const retentionPresets = useMemo(
    () => [
      { days: 7, label: t("retention.presets.days7") },
      { days: 30, label: t("retention.presets.days30") },
      { days: 60, label: t("retention.presets.days60") },
      { days: 90, label: t("retention.presets.days90") },
      { days: 365, label: t("retention.presets.year1") },
    ],
    [t]
  );
  const [showCustom, setShowCustom] = useState(valueIsCustomRetention(value));
  const [customDays, setCustomDays] = useState(
    valueIsCustomRetention(value) ? String(value) : ""
  );
  const [pendingValue, setPendingValue] = useState<number | null>(null);
  const reduceModal = useCreateModal();

  const customInputRef = useRef<HTMLInputElement>(null);
  const focusCustomOnShowRef = useRef(false);
  const selectWrapperRef = useRef<HTMLDivElement>(null);
  const reopenPresetsRef = useRef(false);
  // True while the presets are open in place of a stored custom value. The
  // select gives no close signal, so while it is set, a pointer down outside
  // the field and its list, or Escape, returns to the custom input.
  const [presetsReopened, setPresetsReopened] = useState(false);
  const pickedPresetRef = useRef(false);

  const syncToValue = (v: number | null) => {
    setShowCustom(valueIsCustomRetention(v));
    setCustomDays(valueIsCustomRetention(v) ? String(v) : "");
  };

  const lastSavedRef = useRef(value);
  useEffect(() => {
    if (value === lastSavedRef.current) return;
    lastSavedRef.current = value;
    syncToValue(value);
  }, [value]);

  useEffect(() => {
    if (showCustom && focusCustomOnShowRef.current) {
      customInputRef.current?.focus();
      focusCustomOnShowRef.current = false;
    }
  }, [showCustom]);

  useEffect(() => {
    if (!showCustom && reopenPresetsRef.current) {
      const trigger = selectWrapperRef.current?.querySelector("input");
      trigger?.focus();
      trigger?.click();
      reopenPresetsRef.current = false;
    }
  }, [showCustom]);

  useEffect(() => {
    if (!presetsReopened) return;
    const revert = () => {
      setPresetsReopened(false);
      if (valueIsCustomRetention(value)) setShowCustom(true);
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (selectWrapperRef.current?.contains(target)) return;
      if (target.closest('[role="listbox"]')) return;
      revert();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") revert();
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  }, [presetsReopened, value]);

  // Only read while in select mode. A stored custom value (transiently visible
  // here after "More") maps to no option, so the select is left empty and the
  // trigger shows the placeholder until the user picks.
  // Below Enterprise a stored custom value cannot change, so the locked list
  // shows it as "Custom Retention" rather than the editable input.
  const selectValue =
    value === null
      ? FOREVER_RETENTION_VALUE
      : valueIsCustomRetention(value)
        ? enterpriseTier
          ? ""
          : CUSTOM_RETENTION_VALUE
        : String(value);

  const persist = (next: number | null) => {
    lastSavedRef.current = next;
    onSave(next);
  };

  const requestPersist = (next: number | null) => {
    if (next === value) return;
    if (isRetentionReduction(value, next)) {
      setPendingValue(next);
      reduceModal.toggle(true);
      return;
    }
    persist(next);
  };

  const handleSelectChange = (next: string) => {
    setPresetsReopened(false);
    if (next === "") return;
    if (next === CUSTOM_RETENTION_VALUE) {
      focusCustomOnShowRef.current = true;
      setShowCustom(true);
      return;
    }
    pickedPresetRef.current = true;
    setShowCustom(false);
    requestPersist(
      next === FOREVER_RETENTION_VALUE ? null : parseInt(next, 10)
    );
  };

  const handleSelectBlur = () => {
    if (!pickedPresetRef.current && valueIsCustomRetention(value)) {
      setShowCustom(true);
    }
    setPresetsReopened(false);
    pickedPresetRef.current = false;
  };

  const handleCustomBlur = () => {
    if (customDays.trim() === "") {
      setShowCustom(false);
      requestPersist(null);
      return;
    }
    if (!isValidCustomRetention(customDays)) {
      syncToValue(value);
      return;
    }

    const parsed = parseInt(customDays, 10);
    const normalized = String(parsed);
    if (normalized !== customDays) setCustomDays(normalized);
    requestPersist(parsed);
  };

  const handleRestoreDefault = () => {
    setShowCustom(false);
    requestPersist(null);
  };

  const handleReopenPresets = () => {
    reopenPresetsRef.current = true;
    setPresetsReopened(true);
    setShowCustom(false);
  };

  const handleConfirmReduction = () => {
    if (pendingValue !== null) persist(pendingValue);
    reduceModal.toggle(false);
  };

  const handleCancelReduction = () => {
    reduceModal.toggle(false);
    syncToValue(value);
  };

  const customInvalid =
    customDays !== "" && !isValidCustomRetention(customDays);

  const presetOptions: SelectOption[] = retentionPresets.map((preset) => ({
    value: String(preset.days),
    title: preset.label,
  }));
  const foreverOption: SelectOption = {
    value: FOREVER_RETENTION_VALUE,
    title: t("retention.forever.label"),
  };
  const customOption: SelectOption = {
    value: CUSTOM_RETENTION_VALUE,
    title: t("retention.custom.label"),
  };

  const iconButtonProps = {
    prominence: "tertiary",
    size: "xs",
    type: "button",
    disabled,
  } as const;

  return (
    <Section gap={2} alignItems="stretch" height="fit">
      {enterpriseTier && showCustom ? (
        <Section gap={1} alignItems="stretch" height="fit">
          <InputTypeIn
            ref={customInputRef}
            inputMode="numeric"
            pattern="[0-9]*"
            placeholder={t("retention.custom.placeholder")}
            value={customDays}
            onChange={(e) => setCustomDays(e.target.value)}
            onBlur={handleCustomBlur}
            variant={
              disabled ? "disabled" : customInvalid ? "error" : undefined
            }
            rightChildren={
              <Section flexDirection="row" gap={0.5} width="fit" height="fit">
                <Button
                  icon={SvgRevert}
                  tooltip={t("retention.custom.restoreTooltip")}
                  onClick={handleRestoreDefault}
                  {...iconButtonProps}
                />
                <Button
                  icon={SvgChevronDown}
                  tooltip={t("retention.custom.moreTooltip")}
                  onClick={handleReopenPresets}
                  {...iconButtonProps}
                />
              </Section>
            }
          />
          {customInvalid && (
            <Text font="secondary-body" color="text-03">
              {t("retention.custom.invalidError", {
                max: String(MAX_RETENTION_DAYS),
              })}
            </Text>
          )}
        </Section>
      ) : (
        <div ref={selectWrapperRef} className="w-full">
          <InputSingleSelect
            value={selectValue}
            onValueChange={handleSelectChange}
            onBlur={handleSelectBlur}
            disabled={disabled}
            placeholder={tInputSelect("placeholder.fallback")}
            options={
              enterpriseTier
                ? [foreverOption, ...presetOptions, { options: [customOption] }]
                : lockForEnterprise([
                    foreverOption,
                    ...presetOptions,
                    customOption,
                  ])
            }
          />
        </div>
      )}

      <reduceModal.Provider>
        {pendingValue !== null && (
          <GenericConfirmModal
            title={t("retention.reduceModal.title")}
            message={t("retention.reduceModal.message", { days: pendingValue })}
            confirmText={t("retention.reduceModal.confirmLabel")}
            onClose={handleCancelReduction}
            onConfirm={handleConfirmReduction}
          />
        )}
      </reduceModal.Provider>
    </Section>
  );
}
