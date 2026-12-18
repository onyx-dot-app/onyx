"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Section, toast } from "@opal/layouts";
import { useTranslations } from "next-intl";
import type { KeyedMutator } from "swr";
import { BlockingScreen } from "@/layouts/BlockingScreen";
import { usePlaygroundOnboarding } from "@/lib/playground-onboarding/hooks";
import {
  ONBOARDING_STEPS,
  nextStep,
  previousStep,
} from "@/lib/playground-onboarding/steps";
import {
  runCompanyLookup,
  updateOnboarding,
} from "@/lib/playground-onboarding/svc";
import type {
  OnboardingUpdate,
  PlaygroundOnboarding,
} from "@/lib/playground-onboarding/types";
import useCCPairs from "@/hooks/useCCPairs";
import { submitFiles } from "@/lib/connectors/svc";
import { refreshPlaygroundCaps } from "@/lib/playground/hooks";
import { useUser } from "@/providers/UserProvider";
import IndexingStep from "@/sections/playground-onboarding/IndexingStep";
import IndustryStep from "@/sections/playground-onboarding/IndustryStep";
import OnboardingCard from "@/sections/playground-onboarding/OnboardingCard";
import QuestionStep from "@/sections/playground-onboarding/QuestionStep";
import SourceStep from "@/sections/playground-onboarding/SourceStep";
import UploadStep from "@/sections/playground-onboarding/UploadStep";
import { usePlaygroundRefusalToast } from "@/lib/playground-sales/hooks";
import { FetchError } from "@/lib/fetcher";

/** The playground's onboarding over the app, for the workspace creator until
 * they finish it. */
export default function PlaygroundOnboardingGate() {
  const { user } = useUser();
  const { record, mutate } = usePlaygroundOnboarding();

  if (!user || !record || record.owner_user_id !== user.id) return null;
  return <Onboarding record={record} mutate={mutate} />;
}

/** The steps up to industry, which shows the lookup's answer. */
const LOOKUP_STEPS = ONBOARDING_STEPS.slice(
  0,
  ONBOARDING_STEPS.indexOf("industry") + 1
);

/** The lookup fields are set once; keep them from whichever copy has them. */
function withLookup(
  next: PlaygroundOnboarding,
  other: PlaygroundOnboarding | null | undefined
): PlaygroundOnboarding {
  return other?.lookup_done && !next.lookup_done
    ? { ...next, company: other.company, lookup_done: true }
    : next;
}

interface OnboardingProps {
  record: PlaygroundOnboarding;
  mutate: KeyedMutator<PlaygroundOnboarding | null>;
}

function Onboarding({ record, mutate }: OnboardingProps) {
  const t = useTranslations("onboarding.playground");
  const tConnectors = useTranslations("admin.connectorsList");
  const showRefusal = usePlaygroundRefusalToast();
  const [saving, setSaving] = useState(false);
  // One save at a time: two would race to set the step. The ref also holds
  // back a second click in the same tick.
  const savingRef = useRef(false);
  const [lookupFailed, setLookupFailed] = useState(false);
  // The file upload is a screen of the source step, so Back returns to the
  // sources, except while the files are sent.
  const [upload, setUpload] = useState<"closed" | "open" | "sending">("closed");
  // Set once a file connector exists, even when the connector list has not
  // caught up.
  const [uploaded, setUploaded] = useState(false);
  const { refetch: refetchConnectors } = useCCPairs(record.step === "source");
  const lookupStarted = useRef(false);

  // Started at once, so the answer is ready by the industry question. The
  // cache writes below are plain values, not promises, so neither the lookup
  // nor a save can make SWR drop the other's write.
  const lookupNeeded =
    !record.lookup_done && LOOKUP_STEPS.includes(record.step);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- starts the company lookup request once and writes its answer into the SWR cache
  useEffect(() => {
    if (!lookupNeeded || lookupStarted.current) return;
    lookupStarted.current = true;
    runCompanyLookup()
      .then((found) =>
        mutate((current) => current && withLookup(current, found), {
          revalidate: false,
        })
      )
      .catch(() => setLookupFailed(true));
  }, [lookupNeeded, mutate]);

  const save = useCallback(
    async (update: OnboardingUpdate): Promise<void> => {
      if (savingRef.current) return;
      savingRef.current = true;
      setSaving(true);
      try {
        const saved = await updateOnboarding(update);
        await mutate((current) => withLookup(saved, current), {
          revalidate: false,
        });
      } catch {
        toast.error(t("saveFailed.error"));
      } finally {
        savingRef.current = false;
        setSaving(false);
      }
    },
    [mutate, t]
  );

  const moveToIndexing = useCallback(
    () => void save({ step: "indexing" }),
    [save]
  );

  /** Creates the file connector, then shows the sources again, which move on.
   * A failure after the connector exists moves on too, so a retry cannot make
   * a second one. */
  async function uploadFiles(files: File[]): Promise<void> {
    setUpload("sending");
    let created = false;
    try {
      created =
        (await submitFiles(
          files,
          t("source.upload.connectorName"),
          "public"
        )) !== null;
    } catch (error) {
      if (!showRefusal(error)) {
        toast.error(
          error instanceof FetchError
            ? error.message
            : tConnectors("add.fileUploadFailed.toast")
        );
      }
    }
    const connectors = await refetchConnectors();
    if (created || connectors?.length) {
      void refreshPlaygroundCaps();
      setUploaded(true);
      setUpload("closed");
    } else {
      setUpload("open");
    }
  }

  /** Saves an answer and moves to the next step. */
  function answer(update: OnboardingUpdate): void {
    void save({ ...update, step: nextStep(record.step) });
  }

  let content: React.ReactNode;
  switch (record.step) {
    case "role":
    case "team_size":
    case "use_case":
      content = (
        <QuestionStep
          field={record.step}
          record={record}
          disabled={saving}
          onAnswer={answer}
        />
      );
      break;
    case "industry":
      content = (
        <IndustryStep
          record={record}
          lookupPending={!record.lookup_done && !lookupFailed}
          disabled={saving}
          onAnswer={answer}
        />
      );
      break;
    case "source":
      content =
        upload === "closed" ? (
          <SourceStep
            record={record}
            disabled={saving}
            onSkip={() => void save({ source_skipped: true, step: "done" })}
            connectorAdded={uploaded}
            onUpload={() => setUpload("open")}
            onConnectorAdded={moveToIndexing}
          />
        ) : (
          <UploadStep
            description={t(`source.description.${record.use_case ?? "other"}`)}
            busy={upload === "sending"}
            onStart={(files) => void uploadFiles(files)}
          />
        );
      break;
    case "indexing":
      content = (
        <IndexingStep
          disabled={saving}
          onGoToChat={() => void save({ step: "done" })}
        />
      );
      break;
    case "done":
      return null;
    default: {
      const unhandled: never = record.step;
      return unhandled;
    }
  }

  const previous = previousStep(record.step);
  const back =
    record.step === "source" && upload !== "closed"
      ? () => setUpload("closed")
      : previous && (() => void save({ step: previous }));
  return (
    <BlockingScreen>
      {/* 43rem leaves the card's content 37rem wide: past CardGrid's 36rem
          step, so the longer lists show two columns. */}
      <Section height="fit" padding={4} className="max-w-[43rem]">
        <OnboardingCard
          step={record.step}
          onBack={back}
          backDisabled={saving || upload === "sending"}
        >
          {content}
        </OnboardingCard>
      </Section>
    </BlockingScreen>
  );
}
