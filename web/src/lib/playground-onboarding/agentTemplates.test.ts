import { createTranslator } from "next-intl";
import en from "@/i18n/messages/en.json";
import { agentAvatarIconMap } from "@/refresh-components/avatars/CustomAgentAvatar";
import {
  guidedAgentDraft,
  guidedAgentTemplates,
  guidedAgentUseCase,
} from "@/lib/playground-onboarding/agentTemplates";
import type { UseCase } from "@/lib/playground-onboarding/types";

const t = createTranslator({
  locale: "en",
  messages: en,
  namespace: "onboarding.playground.guidedAgent",
});

const USE_CASES: UseCase[] = ["hr", "engineering", "support", "sales", "other"];
const ALL_TEMPLATES = USE_CASES.flatMap((useCase) =>
  guidedAgentTemplates(useCase, t)
);

describe("guided agent templates", () => {
  it("offers three different templates per use case", () => {
    for (const useCase of USE_CASES) {
      expect(guidedAgentTemplates(useCase, t)).toHaveLength(3);
    }
    expect(new Set(ALL_TEMPLATES.map((template) => template.id)).size).toBe(15);
  });

  it("lists the HR templates in picker order", () => {
    expect(
      guidedAgentTemplates("hr", t).map((template) => template.name)
    ).toEqual(["HR helper", "New-hire guide", "Policy checker"]);
  });

  it("gives a workspace with no use case the general set", () => {
    expect(guidedAgentUseCase(null)).toBe("other");
    expect(guidedAgentUseCase(undefined)).toBe("other");
    expect(guidedAgentUseCase("sales")).toBe("sales");
  });

  it("fills every template from the catalog with three starters", () => {
    for (const template of ALL_TEMPLATES) {
      expect(template.name).not.toBe("");
      expect(template.description).not.toBe("");
      expect(template.instructions).not.toBe("");
      expect(template.starter_messages).toHaveLength(3);
      expect(template.starter_messages.every((s) => s !== "")).toBe(true);
    }
  });

  it("uses avatar icons the editor can draw", () => {
    for (const template of ALL_TEMPLATES) {
      expect(agentAvatarIconMap).toHaveProperty(template.icon_name);
    }
  });

  it("turns a template into a public editor draft with knowledge on", () => {
    const [template] = guidedAgentTemplates("engineering", t);
    if (!template) throw new Error("no engineering template");

    expect(guidedAgentDraft(template)).toEqual({
      name: "Engineering helper",
      description: template.description,
      instructions: template.instructions,
      starter_messages: template.starter_messages,
      icon_name: "Terminal",
      enable_knowledge: true,
      is_public: true,
    });
  });
});
