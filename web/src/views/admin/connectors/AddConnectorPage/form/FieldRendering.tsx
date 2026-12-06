import React, { FC, useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import { getSourceDisplayName } from "@/lib/connectors/utils";
import type {
  BooleanOption,
  TabOption,
  TextSubDescriptionKey,
} from "@/lib/connectors/types";
import { MultiSelectField } from "@/components/Field";
import type { ConfigurableSources } from "@/lib/connectors/types/source";
import type { CredentialValues } from "@/lib/credentials/types";
import CollapsibleSection from "@/app/admin/agents/CollapsibleSection";
import {
  Button,
  InputKeyValue,
  InputNumber,
  MessageCard,
  Tabs,
  Text as OpalText,
} from "@opal/components";
import { getIn, useField, useFormikContext } from "formik";
import {
  Content,
  InputHorizontal,
  InputErrorText,
  InputVertical,
  Label,
  Section,
} from "@opal/layouts";
import { SvgRefreshCw } from "@opal/icons";
import { useConnectorCheckActions } from "@/views/admin/connectors/AddConnectorPage/form/checkActions";
import {
  InputCheckboxField,
  InputMultiUploadField,
  InputSingleSelectField,
  InputSingleUploadField,
  InputSwitchField,
} from "@opal/form";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import TextListField from "@/refresh-components/form/TextListField";
import { FormikField } from "@/refresh-components/form/FormikField";
import InputTextAreaField from "@/refresh-components/form/InputTextAreaField";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import FindingListField from "@/views/admin/connectors/AddConnectorPage/form/FindingListField";
import type { StoredReportScope } from "@/lib/connectors/checks/findings";
import {
  useFieldCheckError,
  useOptionsFinding,
} from "@/lib/connectors/checks/hooks";
import type {
  ListOption,
  StringWithDescription,
} from "@/lib/connectors/types/form";
import { escapeMarkdown, markdown } from "@opal/utils";
import { MICROSOFT_RU_PER_MINUTE_FIELD_NAME } from "@/lib/connectors/connectors";
import MicrosoftRateBudgetNote from "@/views/admin/connectors/AddConnectorPage/form/MicrosoftRateBudgetNote";

// Define a general type for form values
type FormValues = Record<string, any>;

interface TabsFieldProps {
  tabField: TabOption;
  values: any;
  connector: ConfigurableSources;
  currentCredential: CredentialValues | null;
  reportScope: StoredReportScope | null;
}

const TabsField: FC<TabsFieldProps> = ({
  tabField,
  values,
  connector,
  currentCredential,
  reportScope,
}) => {
  const t = useTranslations("admin.connectorsList");
  const { setFieldValue } = useFormikContext<FormValues>();

  const resolvedLabel =
    typeof tabField.label === "function"
      ? tabField.label(currentCredential)
      : tabField.label;
  const resolvedDescription =
    typeof tabField.description === "function"
      ? tabField.description(currentCredential)
      : tabField.description;

  return (
    <Section gap={2} alignItems="start">
      {tabField.label && (
        <Content
          font="main-content-emphasis"
          title={resolvedLabel ?? ""}
          description={resolvedDescription}
        />
      )}

      {/* Ensure there's at least one tab before rendering */}
      {tabField.tabs.length === 0 ? (
        <OpalText font="secondary-body" color="text-03">
          {t("tabs.empty.label")}
        </OpalText>
      ) : (
        <Tabs
          // Space between the tab strip and the fields of the open tab.
          gap={4}
          value={
            values[tabField.name] ??
            tabField.defaultTab ??
            tabField.tabs[0]?.value
          }
          onValueChange={(newTab) => {
            // The new tab's fields show their errors once used or on Create,
            // not as soon as the tab opens.
            setFieldValue(tabField.name, newTab);
            // Clear values from other tabs but preserve defaults
            tabField.tabs.forEach((tab) => {
              if (tab.value !== newTab) {
                tab.fields.forEach((field) => {
                  // Only clear if not default value
                  if (!Object.is(values[field.name], field.default)) {
                    setFieldValue(field.name, field.default);
                  }
                });
              }
            });
          }}
        >
          <Tabs.List>
            {tabField.tabs.map((tab) => (
              <Tabs.Trigger key={tab.value} value={tab.value}>
                {tab.label}
              </Tabs.Trigger>
            ))}
          </Tabs.List>
          {tabField.tabs.map((tab) => (
            <Tabs.Content key={tab.value} value={tab.value}>
              <Section gap={3} alignItems="start">
                {tab.fields.map((subField) => {
                  // Check visibility condition first
                  if (
                    subField.visibleCondition &&
                    !subField.visibleCondition(values, currentCredential)
                  ) {
                    return null;
                  }

                  return (
                    <RenderField
                      key={subField.name}
                      field={subField}
                      values={values}
                      connector={connector}
                      currentCredential={currentCredential}
                      reportScope={reportScope}
                    />
                  );
                })}
              </Section>
            </Tabs.Content>
          ))}
        </Tabs>
      )}
    </Section>
  );
};

interface CheckboxTabsFieldProps {
  option: BooleanOption & Required<Pick<BooleanOption, "tabLabels">>;
  label: string;
  disabled: boolean;
}

/**
 * A checkbox option shown as two tabs. The tab labels name both choices, so
 * the label only names the tab strip for assistive technology.
 */
interface ListAvailabilityProps {
  connector: ConfigurableSources;
  availability: NonNullable<ListOption["availableCount"]>;
  reportScope: StoredReportScope | null;
}

/**
 * How many options a discovery check found for a list, once it has run, and
 * a button that runs the listing again without opening the checks.
 */
function ListAvailability({
  connector,
  availability,
  reportScope,
}: ListAvailabilityProps) {
  const t = useTranslations("admin.connectorsList");
  const checkActions = useConnectorCheckActions();
  // A refresh that finds nothing shows 0, not an older count.
  const finding = useOptionsFinding(
    connector,
    availability.finding,
    reportScope,
    true
  );
  if (finding === null && checkActions === null) return null;
  return (
    <Section flexDirection="row" width="fit" height="fit" gap={0.5}>
      {finding && (
        <OpalText font="secondary-body" color="text-03">
          {t(
            // SAFETY: a config label is a key of `admin.connectorsList`;
            // `connectorCopy.test.ts` checks each one against en.json.
            availability.label as Parameters<typeof t>[0],
            {
              count: finding.options.length,
              more: finding.truncated ? "true" : "false",
            }
          )}
        </OpalText>
      )}
      {checkActions && (
        <Button
          icon={SvgRefreshCw}
          prominence="internal"
          size="sm"
          type="button"
          tooltip={t("field.availableRefresh.tooltip")}
          aria-label={t("field.availableRefresh.tooltip")}
          onClick={() => checkActions.runCheck(availability.checkId)}
        />
      )}
    </Section>
  );
}

function CheckboxTabsField({
  option,
  label,
  disabled,
}: CheckboxTabsFieldProps) {
  const t = useTranslations("admin.connectorsList.checkboxTabs");
  const [{ value }, { error, touched }, { setValue, setTouched }] = useField<
    boolean | undefined
  >(option.name);
  // The tab strip carries strings; the form value stays a boolean.
  return (
    <Section gap={1} alignItems="start">
      <Tabs
        value={String(value ?? option.default ?? false)}
        onValueChange={(next) => {
          setTouched(true, false);
          setValue(next === "true");
        }}
      >
        <Tabs.List aria-label={label}>
          <Tabs.Trigger value="true" disabled={disabled}>
            {t(option.tabLabels.true)}
          </Tabs.Trigger>
          <Tabs.Trigger value="false" disabled={disabled}>
            {t(option.tabLabels.false)}
          </Tabs.Trigger>
        </Tabs.List>
      </Tabs>
      {touched && error && (
        <OpalText font="secondary-body" color="status-error-05" role="alert">
          {error}
        </OpalText>
      )}
    </Section>
  );
}

interface CheckboxFieldProps {
  name: string;
  label: string | RichStr;
  description: string | RichStr | undefined;
  disabled: boolean;
}

/**
 * A boolean option with the checkbox in the icon slot, left of the title.
 * The label around it hands a click on the title or description to the
 * checkbox.
 */
function CheckboxField({
  name,
  label,
  description,
  disabled,
}: CheckboxFieldProps) {
  // A stable component identity keeps React from remounting the checkbox.
  const ariaLabel: string = typeof label === "string" ? label : label.raw;
  const checkboxIcon = useMemo<IconFunctionComponent>(() => {
    function CheckboxIcon() {
      return (
        <InputCheckboxField
          name={name}
          aria-label={ariaLabel}
          disabled={disabled}
        />
      );
    }
    return CheckboxIcon;
  }, [name, ariaLabel, disabled]);

  return (
    <Label disabled={disabled}>
      <Content
        font="main-ui-action"
        icon={checkboxIcon}
        title={label}
        description={description}
      />
    </Label>
  );
}

interface ToggleFieldProps {
  name: string;
  label: string | RichStr;
  description: string | RichStr | undefined;
  disabled: boolean;
}

/** A boolean option as a switch, with its title and description on the left. */
function ToggleField({ name, label, description, disabled }: ToggleFieldProps) {
  return (
    <InputHorizontal
      withLabel
      disabled={disabled}
      title={label}
      description={description}
    >
      <InputSwitchField name={name} disabled={disabled} />
    </InputHorizontal>
  );
}

interface RenderFieldProps {
  field: any;
  values: any;
  connector: ConfigurableSources;
  currentCredential: CredentialValues | null;
  /** The stored check reports that can list a field's options. */
  reportScope: StoredReportScope | null;
}

export const RenderField: FC<RenderFieldProps> = ({
  field,
  values,
  connector,
  currentCredential,
  reportScope,
}) => {
  const t = useTranslations("admin.connectorsList");
  const { setFieldValue, setFieldTouched, errors, touched } =
    useFormikContext<FormValues>(); // Get Formik's context functions
  // A failed check that judges this field shows as its error, unless the
  // form's own validation already has one for it.
  const checkError: string | null = useFieldCheckError(
    connector,
    field.name,
    reportScope
  );
  const fieldError: string | undefined =
    getIn(errors, field.name) === undefined
      ? (checkError ?? undefined)
      : undefined;
  // The error a field shows itself, under its input: its Formik error once
  // touched, else a check's.
  const formikError: unknown = getIn(errors, field.name);
  const shownError: string | undefined =
    getIn(touched, field.name) && typeof formikError === "string"
      ? formikError
      : fieldError;

  // Labels/descriptions may be i18n message keys (e.g. "connectors.directory.*");
  // resolve those against the connectorsList catalog and pass everything else
  // through unchanged.
  // SAFETY: a value starting with "connectors." is a key of the
  // `admin.connectorsList` catalog; `connectorCopy.test.ts` checks each one
  // against en.json.
  const isConnectorMessageKey = (
    value: string,
  ): value is Parameters<typeof t>[0] => value.startsWith("connectors.");
  function translateIfKey(value: string): string;
  function translateIfKey(value: undefined): undefined;
  function translateIfKey(value: string | undefined): string | undefined {
    return typeof value === "string" && isConnectorMessageKey(value)
      ? t(value)
      : value;
  }

  const label = translateIfKey(
    typeof field.label === "function"
      ? field.label(currentCredential)
      : field.label
  );
  // A `string_tab` description with arguments (e.g. the GitHub owner key) is
  // formatted in the branch below; translating it eagerly here would call `t`
  // without those arguments and error on every render, and the result is
  // discarded anyway. Fields without `descriptionValues` translate as before.
  const description =
    field.type === "string_tab" && field.descriptionValues !== undefined
      ? undefined
      : translateIfKey(
          typeof field.description === "function"
            ? field.description(currentCredential)
            : field.description
        );
  const disabled =
    typeof field.disabled === "function"
      ? field.disabled(currentCredential)
      : (field.disabled ?? false);
  const initialValue =
    typeof field.initial === "function"
      ? field.initial(currentCredential)
      : (field.initial ?? "");
  const subDescriptionKey: TextSubDescriptionKey | undefined =
    field.type === "text" ? field.subDescription : undefined;
  // Config descriptions carry inline markdown, such as links and `code`.
  const richDescription: RichStr | undefined =
    typeof description === "string" && description
      ? markdown(description)
      : undefined;
  // A description with form arguments (e.g. the GitHub owner) is formatted
  // here; without its arguments it is hidden.
  const descriptionArgs: Record<string, string> | null | undefined =
    field.type === "string_tab" ? field.descriptionValues?.(values) : undefined;
  const stringTabDescription: RichStr | undefined =
    descriptionArgs === undefined
      ? richDescription
      : descriptionArgs === null
        ? undefined
        : markdown(
            t(
              // SAFETY: a config description is a key of
              // `admin.connectorsList`; `connectorCopy.test.ts` checks each
              // one against en.json.
              field.description as Parameters<typeof t>[0],
              Object.fromEntries(
                Object.entries(descriptionArgs).map(([name, value]) => [
                  name,
                  escapeMarkdown(value),
                ])
              )
            )
          );
  const checkActions = useConnectorCheckActions();
  const testCheck: { checkId: string; label: string } | undefined =
    field.type === "text" ? field.testCheck : undefined;
  // A text field's placeholder can follow the form's values. A
  // "connectors." key (see `isConnectorMessageKey`) is translated; anything
  // else passes through unchanged.
  const textPlaceholder: string | undefined = translateIfKey(
    field.type === "text"
      ? typeof field.placeholder === "function"
        ? field.placeholder(values)
        : field.placeholder
      : undefined
  );
  const optionalSuffix: string | undefined = field.optional
    ? t("field.optionalSuffix.label")
    : undefined;

  // Prepopulate the field with initialValue. A field that the credential
  // disables takes the credential's value, also over a value entered before
  // the credential was selected.
  useEffect(() => {
    const field_value = values[field.name];
    if (
      initialValue &&
      (field_value === undefined || (disabled && field_value !== initialValue))
    ) {
      setFieldValue(field.name, initialValue);
    }
  }, [field.name, initialValue, disabled, setFieldValue, values]);

  if (field.type === "tab") {
    return (
      <TabsField
        tabField={field}
        values={values}
        connector={connector}
        currentCredential={currentCredential}
        reportScope={reportScope}
      />
    );
  }

  const fieldContent = (
    <>
      {field.type === "file" ? (
        // The field name ties the label to the upload and shows the field's
        // Formik error under it.
        <InputVertical
          withLabel={field.name}
          disabled={disabled}
          title={label}
          subDescription={richDescription}
          suffix={optionalSuffix}
        >
          {field.multiple === false ? (
            <InputSingleUploadField
              name={field.name}
              mode="file"
              accept={field.accept}
              variant={disabled ? "disabled" : undefined}
            />
          ) : (
            <InputMultiUploadField
              name={field.name}
              accept={field.accept}
              variant={disabled ? "disabled" : undefined}
            />
          )}
        </InputVertical>
      ) : field.type === "list" ? (
        <InputVertical
          disabled={disabled}
          title={label}
          description={richDescription}
          rightChildren={
            field.availableCount && (
              <ListAvailability
                connector={connector}
                availability={field.availableCount}
                reportScope={reportScope}
              />
            )
          }
          suffix={optionalSuffix}
        >
          {field.optionsFinding !== undefined ? (
            <FindingListField
              name={field.name}
              connector={connector}
              findingKey={field.optionsFinding}
              reportScope={reportScope}
              plain={field.plainListCondition?.(values) === true}
              placeholder={t("optionsListInput.placeholder", {
                label: label.toLowerCase(),
              })}
              plainPlaceholder={t("listInput.placeholder", {
                label: label.toLowerCase(),
              })}
              disabled={disabled}
            />
          ) : (
            <TextListField
              name={field.name}
              placeholder={
                field.placeholder ??
                t("listInput.placeholder", { label: label.toLowerCase() })
              }
              disabled={disabled}
            />
          )}
        </InputVertical>
      ) : field.type === "string_pair_list" ? (
        <InputVertical
          disabled={disabled}
          title={label}
          subDescription={richDescription}
          suffix={optionalSuffix}
        >
          {/* InputKeyValue edits { key, value } rows; the config names the
            keys each row saves under, such as { source, target }. */}
          <FormikField<Record<string, string>[] | undefined>
            name={field.name}
            render={(formikField, helper) => (
              <InputKeyValue
                keyTitle={field.leftLabel}
                valueTitle={field.rightLabel}
                keyPlaceholder={field.leftPlaceholder}
                valuePlaceholder={field.rightPlaceholder}
                items={(formikField.value ?? []).map((row) => ({
                  key: row[field.leftKey] ?? "",
                  value: row[field.rightKey] ?? "",
                }))}
                onChange={(items) =>
                  void helper.setValue(
                    items.map((item) => ({
                      [field.leftKey]: item.key,
                      [field.rightKey]: item.value,
                    }))
                  )
                }
              />
            )}
          />
        </InputVertical>
      ) : field.type === "select" ? (
        // The field name ties the label to the select's id and shows the
        // field's Formik error under it.
        <InputVertical
          withLabel={field.name}
          disabled={disabled}
          title={label}
          subDescription={richDescription}
          suffix={optionalSuffix}
        >
          <InputSingleSelectField
            name={field.name}
            id={field.name}
            placeholder={t("selectInput.emptyOption.label")}
            disabled={disabled}
            options={[
              {
                options: (field.options ?? []).map(
                  (option: StringWithDescription) => ({
                    value: option.name,
                    title: option.name,
                    disabled: option.disabled,
                    tooltip: option.tooltip,
                  })
                ),
              },
            ]}
          />
        </InputVertical>
      ) : field.type === "multiselect" ? (
        <MultiSelectField
          name={field.name}
          label={label}
          subtext={description}
          options={
            field.options?.map((option: { value: string; name: string }) => ({
              value: option.value,
              label: option.name,
            })) || []
          }
          selectedInitially={values[field.name] || field.default || []}
          onChange={(selected) => setFieldValue(field.name, selected)}
        />
      ) : field.type === "number" ? (
        <>
          <InputVertical
            withLabel={field.name}
            disabled={disabled}
            title={label}
            subDescription={richDescription}
            suffix={optionalSuffix}
          >
            <FormikField<number | undefined>
              name={field.name}
              render={(formikField, helper, _meta, status) => (
                <InputNumber
                  id={field.name}
                  value={formikField.value ?? null}
                  onChange={(value) => {
                    // InputNumber has no blur callback, so touch on change to
                    // show the field's validation error.
                    void helper.setTouched(true, false);
                    void helper.setValue(value ?? undefined);
                  }}
                  // Some sources take -1 for "no limit", such as a recursion
                  // depth.
                  min={-1}
                  variant={status === "error" ? "error" : "primary"}
                  disabled={disabled}
                />
              )}
            />
          </InputVertical>
          {field.name === MICROSOFT_RU_PER_MINUTE_FIELD_NAME && (
            <MicrosoftRateBudgetNote scope={reportScope} />
          )}
        </>
      ) : field.type === "checkbox" && field.tabLabels ? (
        <CheckboxTabsField option={field} label={label} disabled={disabled} />
      ) : field.type === "checkbox" && field.asCheckbox ? (
        <CheckboxField
          name={field.name}
          label={label}
          description={richDescription}
          disabled={disabled}
        />
      ) : field.type === "checkbox" ? (
        <ToggleField
          name={field.name}
          label={label}
          description={richDescription}
          disabled={disabled}
        />
      ) : field.type === "text" ? (
        // The field name ties the label to the input's id and shows the
        // field's Formik error under it. A field with a test check shows its
        // error itself, between the input and its help row.
        <InputVertical
          withLabel={testCheck ? false : field.name}
          title={label}
          error={testCheck ? undefined : fieldError}
          subDescription={
            testCheck
              ? undefined
              : subDescriptionKey
                ? t(`subDescriptions.${subDescriptionKey}`, {
                    connectorName: getSourceDisplayName(connector) ?? connector,
                  })
                : richDescription
          }
          suffix={optionalSuffix}
        >
          {/* A field with a test check shows its description beside the
              button, under the input. */}
          <Section gap={1} alignItems="stretch" width="full">
            {field.isTextArea ? (
              <InputTextAreaField
                name={field.name}
                // Tests find a config text field by its config name.
                data-testid={field.name}
                placeholder={textPlaceholder}
                // A check's error turns it red as a Formik error does.
                variant={
                  disabled ? "disabled" : fieldError ? "error" : undefined
                }
                rows={1}
                mono={field.mono}
              />
            ) : (
              <InputTypeInField
                name={field.name}
                data-testid={field.name}
                placeholder={textPlaceholder}
                variant={
                  disabled ? "disabled" : fieldError ? "error" : undefined
                }
              />
            )}
            {testCheck && shownError && (
              <InputErrorText type="error">{shownError}</InputErrorText>
            )}
            {testCheck && (
              <Section
                flexDirection="row"
                justifyContent="between"
                alignItems="center"
                gap={4}
                width="full"
              >
                <Section
                  gap={0}
                  alignItems="start"
                  width="fit"
                  // Shrinks and wraps, so the button keeps its width.
                  className="min-w-0 flex-1"
                >
                  {typeof description === "string" &&
                    description.split("\n").map((line) => (
                      <OpalText
                        key={line}
                        font="secondary-body"
                        color="text-03"
                      >
                        {markdown(line)}
                      </OpalText>
                    ))}
                </Section>
                <Section width="fit" height="fit" className="shrink-0">
                  <Button
                    icon={SvgRefreshCw}
                    prominence="secondary"
                    disabled={disabled || checkActions === null}
                    onClick={() => {
                      // A blank query has nothing to test: the field shows
                      // its error instead.
                      const query: unknown = values[field.name];
                      if (typeof query !== "string" || query.trim() === "") {
                        void setFieldTouched(field.name, true, true);
                        return;
                      }
                      checkActions?.runCheck(testCheck.checkId);
                    }}
                  >
                    {testCheck.label}
                  </Button>
                </Section>
              </Section>
            )}
          </Section>
        </InputVertical>
      ) : field.type === "string_tab" ? (
        // A tab with nothing to fill in says what it indexes.
        <MessageCard
          innerPadding={1}
          title={label}
          description={stringTabDescription}
        />
      ) : (
        <>
          {/* oxlint-disable-next-line i18n/no-raw-jsx-text -- developer diagnostic, not copy */}
          INVALID FIELD TYPE
        </>
      )}
    </>
  );

  if (field.wrapInCollapsible) {
    return (
      <CollapsibleSection prompt={label} key={field.name}>
        {fieldContent}
      </CollapsibleSection>
    );
  }

  return <Section alignItems="start">{fieldContent}</Section>;
};
