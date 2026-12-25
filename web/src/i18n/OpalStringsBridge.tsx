"use client";

import { useMemo, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import { OpalStringsProvider, type OpalStrings } from "@opal/strings";
import { getCurrencyParts } from "@opal/components";
import { createLocaleIntegerParser } from "@/i18n/numbers";

interface OpalStringsBridgeProps {
  children: ReactNode;
}

/** Feeds Opal's built-in labels from the `opal` catalog namespace. */
export default function OpalStringsBridge({
  children,
}: OpalStringsBridgeProps) {
  const t = useTranslations("opal");
  const locale = useLocale();
  const strings = useMemo<OpalStrings>(() => {
    // Counts such as "1234~1250" are identifiers, so no grouping separators.
    const digits = new Intl.NumberFormat(locale, { useGrouping: false });
    return {
      close: t("common.close"),
      loading: t("common.loading"),
      settingsHeaderCancel: t("settingsHeader.cancel"),
      confirmationModalCancel: t("confirmationModal.cancel"),
      settingsBodyErrorTitle: (page) => t("settingsBody.error.title", { page }),
      errorStateDescription: t("settingsBody.error.description"),
      loadingPage: t("common.loadingPage"),
      copy: t("common.copy"),
      copied: t("common.copied"),
      copyCode: t("common.copyCode"),
      clear: t("common.clear"),
      clearFile: t("inputFile.clearFile"),
      inputUploadPlaceholder: t("inputUpload.placeholder"),
      inputMultiUploadPlaceholder: t("inputMultiUpload.placeholder"),
      inputMultiUploadDropToAdd: t("inputMultiUpload.dropToAdd"),
      inputMultiUploadDropToAddMore: t("inputMultiUpload.dropToAddMore"),
      inputUploadPasted: t("inputUpload.pasted"),
      inputUploadAttached: t("inputUpload.attached"),
      inputUploadDropToAdd: t("inputUpload.dropToAdd"),
      inputUploadDropToReplace: t("inputUpload.dropToReplace"),
      inputUploadSelect: t("inputUpload.select"),
      inputMultiUploadSelect: t("inputMultiUpload.select"),
      clearFilter: t("common.clearFilter"),
      date: t("common.date"),
      dateRange: t("dateRange.label"),
      dateRangeOneDay: t("dateRange.oneDay"),
      dateRangeSevenDays: t("dateRange.sevenDays"),
      dateRangeOneMonth: t("dateRange.oneMonth"),
      dateRangeThreeMonths: t("dateRange.threeMonths"),
      dateRangeCustom: t("dateRange.custom"),
      dateRangeAllTime: t("dateRange.allTime"),
      dateRangeChooseCustom: t("dateRange.chooseCustom"),
      dateRangeCustomRange: (from, to) =>
        t("dateRange.customRange", { from, to }),
      time: t("common.time"),
      edit: t("common.edit"),
      contentEditSave: t("content.save"),
      contentEditCancel: t("content.cancel"),
      search: t("common.search"),
      progress: t("common.progress"),
      remove: t("common.remove"),
      removeItem: (title) => t("common.removeItem", { title }),
      showFullMessage: t("common.showFullMessage"),
      toastMoreCount: (count) => t("toast.moreCount", { count }),
      toastCloseAll: t("toast.closeAll"),
      selectAnOption: t("common.selectAnOption"),
      openCalendar: t("common.openCalendar"),
      month: t("input.month"),
      day: t("input.day"),
      year: t("input.year"),
      hours: t("input.hours"),
      minutes: t("input.minutes"),
      seconds: t("input.seconds"),
      showPassword: t("input.showPassword"),
      hidePassword: t("input.hidePassword"),
      valueCannotBeRevealed: t("input.valueCannotBeRevealed"),
      scrollTabsLeft: t("tabs.scrollLeft"),
      scrollTabsRight: t("tabs.scrollRight"),
      collapsibleFold: t("collapsible.fold"),
      collapsibleExpand: t("collapsible.expand"),
      collapsibleFoldSection: (title) =>
        t("collapsible.foldSection", { title }),
      collapsibleExpandSection: (title) =>
        t("collapsible.expandSection", { title }),
      sidebarOpen: t("sidebar.open"),
      sidebarClose: t("sidebar.close"),
      dividerViewAll: t("divider.viewAll"),
      contentOptional: t("common.optional"),
      previousPage: t("pagination.previousPage"),
      nextPage: t("pagination.nextPage"),
      goToPage: t("pagination.goToPage"),
      sort: t("table.sort"),
      sortColumn: (title) => t("table.sortColumn", { title }),
      sortBy: t("table.sortBy"),
      manualOrdering: t("table.manualOrdering"),
      sortingOrder: t("table.sortingOrder"),
      ascending: t("table.ascending"),
      descending: t("table.descending"),
      columns: t("table.columns"),
      shownColumns: t("table.shownColumns"),
      alwaysShown: t("table.alwaysShown"),
      dragToReorder: t("table.dragToReorder"),
      viewSelected: t("table.viewSelected"),
      deselectAll: t("table.deselectAll"),
      selectAll: t("table.selectAll"),
      selectRow: t("table.selectRow"),
      selectItemsToContinue: t("table.selectItemsToContinue"),
      selectAnItemToContinue: t("table.selectAnItemToContinue"),
      singleItemSelected: t("table.singleItemSelected"),
      selectedItemCount: (count) => t("table.selectedItemCount", { count }),
      characterCount: (count, limit) =>
        t("characterCount.count", { count, limit }),
      characterCountLimitReached: (limit) =>
        t("characterCount.limitReached", { limit }),
      characterCountOver: (limit) => t("characterCount.over", { limit }),
      imageUpload: t("inputImage.upload"),
      imageEdit: t("inputImage.edit"),
      imageEditButton: t("inputImage.editButton"),
      imageReplace: t("inputImage.replace"),
      imageRemove: t("inputImage.remove"),
      imageOptions: t("inputImage.options"),
      imageInvalidType: t("inputImage.invalidType"),
      imageTooLarge: t("inputImage.tooLarge"),
      imageLoadFailed: t("inputImage.loadFailed"),
      imageSaveFailed: t("inputImage.saveFailed"),
      imageCropTitle: t("inputImage.cropTitle"),
      imageCropDescription: t("inputImage.cropDescription"),
      imageCropArea: t("inputImage.cropArea"),
      imageZoom: t("inputImage.zoom"),
      imageZoomIn: t("inputImage.zoomIn"),
      imageZoomOut: t("inputImage.zoomOut"),
      imageCropReset: t("inputImage.reset"),
      imageCropCancel: t("inputImage.cancel"),
      imageCropSave: t("inputImage.save"),
      colorPick: t("inputColor.pick"),
      comboBoxOpen: t("comboBox.open"),
      comboBoxClose: t("comboBox.close"),
      comboBoxNoOptions: t("comboBox.noOptions"),
      comboBoxOtherOptions: t("comboBox.otherOptions"),
      comboBoxCreate: t("comboBox.create"),
      comboBoxCreateOption: (prefix, value) =>
        t("comboBox.createOption", { prefix, value }),
      selectEmptySet: t("select.emptySet"),
      selectInvalidOption: t("select.invalidOption"),
      selectSearchPlaceholder: t("select.searchPlaceholder"),
      iconTooltipLabel: t("iconTooltip.label"),
      keyValueKey: t("keyValue.key"),
      keyValueValue: t("keyValue.value"),
      keyValueAddLine: t("keyValue.addLine"),
      keyValueAddPair: (keyTitle, valueTitle) =>
        t("keyValue.addPair", { keyTitle, valueTitle }),
      keyValueEmpty: t("keyValue.empty"),
      keyValueEmptyKey: t("keyValue.emptyKey"),
      keyValueDuplicateKey: t("keyValue.duplicateKey"),
      keyValueEmptySummary: (count) => t("keyValue.emptySummary", { count }),
      keyValueDuplicateSummary: (count) =>
        t("keyValue.duplicateSummary", { count }),
      keyValueValidationSummary: (count) =>
        t("keyValue.validationSummary", { count }),
      keyValueGroup: (keyTitle, valueTitle) =>
        t("keyValue.group", { keyTitle, valueTitle }),
      keyValueInput: (label, index) => t("keyValue.input", { label, index }),
      inputNumberOutOfRange: (min, max) =>
        min !== undefined && max !== undefined
          ? t("inputNumber.outOfRange", { min, max })
          : min !== undefined
            ? t("inputNumber.belowMin", { min })
            : t("inputNumber.aboveMax", { max: max ?? 0 }),
      keyValuePairFallback: t("keyValue.pairFallback"),
      keyValueRemovePair: (label, index) =>
        t("keyValue.removePair", { label, index }),
      formatNumber: (value) => digits.format(value),
      parseNumber: createLocaleIntegerParser(digits),
      inputCurrencyAmount: t("inputCurrency.amount"),
      inputCurrencyWhole: t("inputCurrency.whole"),
      inputCurrencyFraction: t("inputCurrency.fraction"),
      inputCurrencyParts: (currency) => getCurrencyParts(locale, currency),
      showing: (range, total) =>
        t.rich("table.showing", { range: () => range, total: () => total }),
      rangeOfTotal: (range, total) =>
        t.rich("pagination.rangeOfTotal", {
          range: () => range,
          total: () => total,
        }),
    };
  }, [t, locale]);
  return (
    <OpalStringsProvider strings={strings}>{children}</OpalStringsProvider>
  );
}
