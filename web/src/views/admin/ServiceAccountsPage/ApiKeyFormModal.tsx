"use client";

import { useState, useMemo } from "react";
import { useTranslations } from "next-intl";
import { useSettings } from "@/lib/settings/hooks";
import { Form, Formik } from "formik";
import * as Yup from "yup";
import {
  createApiKey,
  updateApiKey,
} from "@/views/admin/ServiceAccountsPage/svc";
import type { ApiKeyDescriptor } from "@onyx-ai/shared/api";
import { Modal, Text } from "@opal/components";
import { Button } from "@opal/components";
import { InputTypeIn } from "@opal/components";
import { InputHorizontal, InputVertical, toast, Section } from "@opal/layouts";
import { InputMultiSelectField, InputSwitchField } from "@opal/form";
import { SvgKey, SvgLogOut, SvgOnyxOctagon, SvgUsers } from "@opal/icons";
import { useUserGroups } from "@/lib/hooks";
import { useAdminAgents } from "@/lib/agents/hooks";
import { Dropdown } from "@opal/components";
import LineItem from "@/refresh-components/buttons/LineItem";
import { ShadowDiv } from "@opal/components";
import { cn } from "@opal/utils";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";

interface ApiKeyFormModalProps {
  onClose: () => void;
  onCreateApiKey: (apiKey: ApiKeyDescriptor) => void;
  apiKey?: ApiKeyDescriptor;
}

export default function ApiKeyFormModal({
  onClose,
  onCreateApiKey,
  apiKey,
}: ApiKeyFormModalProps) {
  const t = useTranslations("admin.serviceAccounts");
  const { appName } = useSettings();
  const isUpdate = apiKey !== undefined;
  // A key's access is whatever groups it lands in, so Admin/Basic must be offered too.
  const { data: allGroups, isLoading: groupsLoading } = useUserGroups(true, {
    includeDefault: true,
  });
  const {
    agents,
    isLoading: agentsLoading,
    error: agentsError,
    refresh: refreshAgents,
  } = useAdminAgents();
  const agentOptions = useMemo(
    () =>
      agents.map((agent) => ({
        value: String(agent.id),
        title: agent.name,
        icon: SvgOnyxOctagon,
      })),
    [agents]
  );

  const [searchTerm, setSearchTerm] = useState("");
  const [popoverOpen, setPopoverOpen] = useState(false);

  const dropdownGroups = useMemo(() => {
    if (!allGroups) return [];
    if (searchTerm.length === 0) return allGroups;
    const lower = searchTerm.toLowerCase();
    return allGroups.filter((g) => g.name.toLowerCase().includes(lower));
  }, [allGroups, searchTerm]);

  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="sm" height="lg">
        <Modal.Header
          icon={SvgKey}
          title={
            isUpdate ? t("formModal.title.update") : t("formModal.title.create")
          }
          description={
            isUpdate ? undefined : t("formModal.description", { appName })
          }
          onClose={onClose}
        />
        <Formik
          initialValues={{
            service_account_name: apiKey?.api_key_name || "",
            group_ids: apiKey?.groups.map((g) => g.id) ?? [],
            restrict_personas: apiKey?.restrict_personas ?? false,
            allowed_persona_ids: (apiKey?.allowed_persona_ids ?? []).map(
              String
            ),
            can_read_chat_history: apiKey?.can_read_chat_history ?? true,
          }}
          validationSchema={Yup.object().shape({
            service_account_name: Yup.string()
              .trim()
              .required(t("formModal.name.required")),
            allowed_persona_ids: Yup.array().when("restrict_personas", {
              is: true,
              then: (schema) => schema.min(1, t("formModal.agents.required")),
            }),
          })}
          onSubmit={async (values, formikHelpers) => {
            formikHelpers.setSubmitting(true);

            const payload = {
              name: values.service_account_name || undefined,
              group_ids: values.group_ids,
              restrict_personas: values.restrict_personas,
              allowed_persona_ids: values.restrict_personas
                ? values.allowed_persona_ids.map(Number)
                : [],
              can_read_chat_history: values.can_read_chat_history,
            };

            try {
              let response;
              if (isUpdate) {
                response = await updateApiKey(apiKey.api_key_id, payload);
              } else {
                response = await createApiKey(payload);
              }
              if (response.ok) {
                toast.success(
                  isUpdate
                    ? t("formModal.toasts.updated")
                    : t("formModal.toasts.created")
                );
                if (!isUpdate) {
                  onCreateApiKey(await response.json());
                }
                onClose();
              } else {
                const responseJson = await response.json();
                const errorMsg = responseJson.detail || responseJson.message;
                toast.error(
                  isUpdate
                    ? t("formModal.toasts.updateFailed", { detail: errorMsg })
                    : t("formModal.toasts.createFailed", { detail: errorMsg })
                );
              }
            } catch (e) {
              toast.error(
                e instanceof Error
                  ? e.message
                  : t("formModal.toasts.unexpectedError")
              );
            } finally {
              formikHelpers.setSubmitting(false);
            }
          }}
        >
          {({ isSubmitting, values, setFieldValue, isValid, dirty }) => {
            const memberGroupIds = new Set(values.group_ids);
            const joinedGroups = (allGroups ?? []).filter((g) =>
              memberGroupIds.has(g.id)
            );

            const toggleGroup = (groupId: number) => {
              const next = new Set(memberGroupIds);
              if (next.has(groupId)) {
                next.delete(groupId);
              } else {
                next.add(groupId);
              }
              setFieldValue("group_ids", Array.from(next));
            };

            return (
              <Form className="w-full overflow-visible">
                <Modal.Body>
                  <InputVertical
                    withLabel="service_account_name"
                    title={t("formModal.name.title")}
                  >
                    {/* The field key doubles as the input's DOM name and id,
                        and name="name" reads as a contact-name field to
                        browser autofill (Safari suggests contacts). */}
                    <InputTypeInField
                      name="service_account_name"
                      autoComplete="off"
                      placeholder={t("formModal.name.placeholder")}
                      clearButton
                    />
                  </InputVertical>

                  <InputVertical
                    withLabel="group_ids"
                    title={t("formModal.groups.title")}
                  >
                    <Section
                      gap={2}
                      padding={1}
                      height={
                        joinedGroups.length === 0 && !popoverOpen
                          ? "auto"
                          : 14.5
                      }
                      alignItems="stretch"
                      justifyContent="start"
                      className="bg-background-tint-02 rounded-08"
                    >
                      <Dropdown
                        open={popoverOpen}
                        onOpenChange={setPopoverOpen}
                      >
                        <Dropdown.Trigger asChild typeIn behavior="open">
                          <InputTypeIn
                            data-testid="groups-search-input"
                            value={searchTerm}
                            onChange={(e) => {
                              setSearchTerm(e.target.value);
                              setPopoverOpen(true);
                            }}
                            placeholder={t(
                              "formModal.groups.search.placeholder"
                            )}
                            icon="search"
                            aria-label={t(
                              "formModal.groups.search.placeholder"
                            )}
                          />
                        </Dropdown.Trigger>
                        <Dropdown.Data
                          label={t("formModal.groups.search.placeholder")}
                          query={searchTerm}
                          values={new Set(Array.from(memberGroupIds, String))}
                          onSelect={(option) =>
                            toggleGroup(Number(option.value))
                          }
                          items={
                            groupsLoading
                              ? [
                                  {
                                    kind: "custom",
                                    id: "loading",
                                    disabled: true,
                                    pinned: true,
                                    render: ({ props }) => (
                                      <div {...props}>
                                        <LineItem
                                          skeleton
                                          description={t(
                                            "formModal.groups.loading.description"
                                          )}
                                        >
                                          {t("formModal.groups.loading.title")}
                                        </LineItem>
                                      </div>
                                    ),
                                  },
                                ]
                              : dropdownGroups.length === 0
                                ? [
                                    {
                                      kind: "custom",
                                      id: "no-results",
                                      disabled: true,
                                      pinned: true,
                                      render: ({ props }) => (
                                        <div {...props}>
                                          <LineItem
                                            skeleton
                                            description={t(
                                              "formModal.groups.noResults.description"
                                            )}
                                          >
                                            {t(
                                              "formModal.groups.noResults.title"
                                            )}
                                          </LineItem>
                                        </div>
                                      ),
                                    },
                                  ]
                                : (allGroups ?? []).map((group) => ({
                                    kind: "option",
                                    value: String(group.id),
                                    icon: SvgUsers,
                                    title: group.name,
                                    description: t(
                                      "formModal.groups.memberCount",
                                      {
                                        count: group.member_count,
                                      }
                                    ),
                                  }))
                          }
                        />
                      </Dropdown>

                      <ShadowDiv
                        className={cn(
                          "max-h-[11rem] flex flex-col gap-1 rounded-08"
                        )}
                        shadowHeight={3}
                      >
                        {joinedGroups.length === 0 ? (
                          <LineItem
                            icon={SvgUsers}
                            skeleton
                            interactive={false}
                            description={t(
                              "formModal.groups.empty.description"
                            )}
                          >
                            {t("formModal.groups.empty.title")}
                          </LineItem>
                        ) : (
                          joinedGroups.map((group) => (
                            <div
                              key={group.id}
                              className="bg-background-tint-01 rounded-08"
                            >
                              <LineItem
                                icon={SvgUsers}
                                description={t("formModal.groups.memberCount", {
                                  count: group.member_count,
                                })}
                                rightChildren={
                                  <SvgLogOut height={16} width={16} />
                                }
                                onClick={() => toggleGroup(group.id)}
                              >
                                {group.name}
                              </LineItem>
                            </div>
                          ))
                        )}
                      </ShadowDiv>
                    </Section>
                  </InputVertical>

                  <Text as="p" font="secondary-body" color="text-03">
                    {t("formModal.publicKeyHint")}
                  </Text>

                  <InputHorizontal
                    withLabel="restrict_personas"
                    title={t("formModal.agents.restrict.title")}
                    description={t("formModal.agents.restrict.description")}
                  >
                    <InputSwitchField name="restrict_personas" />
                  </InputHorizontal>

                  {values.restrict_personas && (
                    <InputVertical
                      withLabel="allowed_persona_ids"
                      title={t("formModal.agents.select.title")}
                    >
                      <InputMultiSelectField
                        name="allowed_persona_ids"
                        options={agentOptions}
                        placeholder={
                          agentsLoading
                            ? t("formModal.agents.select.loading")
                            : t("formModal.agents.select.placeholder")
                        }
                        search
                      />
                      {agentsError && (
                        <Section
                          flexDirection="row"
                          justifyContent="between"
                          alignItems="center"
                        >
                          <Text font="secondary-body" color="status-error-05">
                            {t("formModal.agents.select.loadError")}
                          </Text>
                          <Button
                            prominence="tertiary"
                            type="button"
                            onClick={() => refreshAgents()}
                          >
                            {t("formModal.agents.select.retry")}
                          </Button>
                        </Section>
                      )}
                    </InputVertical>
                  )}

                  <InputHorizontal
                    withLabel="can_read_chat_history"
                    title={t("formModal.chatHistory.title")}
                    description={t("formModal.chatHistory.description")}
                  >
                    <InputSwitchField name="can_read_chat_history" />
                  </InputHorizontal>
                </Modal.Body>

                <Modal.Footer>
                  <Button
                    prominence="secondary"
                    type="button"
                    onClick={onClose}
                  >
                    {t("formModal.cancelButton.label")}
                  </Button>
                  <Button
                    disabled={isSubmitting || !isValid || !dirty}
                    type="submit"
                  >
                    {isUpdate
                      ? t("formModal.submitButton.update")
                      : t("formModal.submitButton.create")}
                  </Button>
                </Modal.Footer>
              </Form>
            );
          }}
        </Formik>
      </Modal.Content>
    </Modal>
  );
}
