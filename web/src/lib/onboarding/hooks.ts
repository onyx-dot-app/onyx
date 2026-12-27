"use client";

import { useReducer, useCallback, useEffect, useRef, useState } from "react";
import { onboardingReducer, initialState } from "@/lib/onboarding/reducer";
import {
  DEBUG_FORCE_ONBOARDING,
  onboardingSteps,
} from "@/lib/onboarding/constants";
import {
  OnboardingActions,
  OnboardingActionType,
  OnboardingData,
  OnboardingState,
  OnboardingStep,
} from "@/lib/onboarding/types";
import { getUserAddressedName } from "@/lib/users/svc";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { MinimalAgent } from "@/lib/agents/types";
import { useLanguageModelsForAgent } from "@/lib/languageModels/hooks";
import { useProviderStatus } from "@/components/chat/ProviderContext";

function getOnboardingCompletedKey(userId: string): string {
  return `onyx:onboardingCompleted:${userId}`;
}

// Saved progress lets onboarding resume at the same step after the user
// leaves the page (e.g. for an admin page) and comes back. It lives until
// onboarding is finished or dismissed.
function getOnboardingProgressKey(userId: string): string {
  return `onyx:onboardingProgress:${userId}`;
}

function readOnboardingCompleted(userId: string): boolean {
  try {
    return localStorage.getItem(getOnboardingCompletedKey(userId)) === "true";
  } catch {
    return false;
  }
}

function isOnboardingStep(value: string | null): value is OnboardingStep {
  return Object.values(OnboardingStep).some((step) => step === value);
}

function readOnboardingProgress(userId: string): OnboardingStep | null {
  try {
    const saved = localStorage.getItem(getOnboardingProgressKey(userId));
    return isOnboardingStep(saved) ? saved : null;
  } catch {
    // Storage can be unavailable (e.g. blocked); onboarding then starts fresh.
    return null;
  }
}

function writeOnboardingProgress(userId: string, step: OnboardingStep): void {
  try {
    localStorage.setItem(getOnboardingProgressKey(userId), step);
  } catch {}
}

function clearOnboardingProgress(userId: string): void {
  try {
    localStorage.removeItem(getOnboardingProgressKey(userId));
  } catch {}
}

function useOnboardingState(activeAgent?: MinimalAgent): {
  state: OnboardingState;
  actions: OnboardingActions;
  isLoading: boolean;
  hasProviders: boolean;
  /** False after a failed provider request, when `hasProviders` is a guess. */
  providersKnown: boolean;
} {
  const [state, dispatch] = useReducer(onboardingReducer, initialState);
  const { user, isAdmin } = useUser();
  const { is_playground } = useSettings();
  const isPlayground = is_playground === true;
  // Unknown until the settings arrive, also after a failed request.
  const isLoadingSettings = is_playground === undefined;

  // Get provider data from ProviderContext instead of duplicating the call
  const {
    llmProviders,
    isLoadingProviders,
    hasProviders: hasLlmProviders,
    refreshProviderInfo,
  } = useProviderStatus();

  // Only fetch persona-specific providers (different endpoint)
  const { refetch: refreshPersonaProviders } = useLanguageModelsForAgent(
    activeAgent?.id
  );

  const userName = getUserAddressedName(user);
  const hasInitializedForUserRef = useRef<string | undefined>(undefined);

  // The sequence follows the role alone, so a failed provider request never
  // leaves a member in the admin sequence.
  useEffect(() => {
    // The playground picks the sequence, so wait for the settings.
    if (isLoadingSettings) return;
    dispatch({
      type: OnboardingActionType.SET_STEPS,
      steps: onboardingSteps(isAdmin, isPlayground),
    });
  }, [isAdmin, isPlayground, isLoadingSettings]);

  // Initialize onboarding to the earliest incomplete step — runs once per user
  // after both user data and provider data have loaded.  After initialization,
  // user actions (Next / Prev / goToStep) drive navigation; the effect never
  // re-runs so it cannot override user-driven state (e.g. button active).
  useEffect(() => {
    if (
      isLoadingProviders ||
      isLoadingSettings ||
      // A failed provider request leaves no list; resuming then would treat
      // a connected provider as missing.
      llmProviders === undefined ||
      !user ||
      hasInitializedForUserRef.current === user.id
    ) {
      return;
    }
    hasInitializedForUserRef.current = user.id;
    const steps = onboardingSteps(isAdmin, isPlayground);

    if (userName) {
      dispatch({
        type: OnboardingActionType.UPDATE_DATA,
        payload: { userName },
      });
    }

    // No step blocks Next, so the flow resumes at any saved step.
    const savedStep = readOnboardingProgress(user.id);
    if (savedStep !== null && steps.includes(savedStep)) {
      dispatch({ type: OnboardingActionType.GO_TO_STEP, step: savedStep });
    }
    // Otherwise the flow starts at its first step: no step is skipped, even
    // one that is already done.
  }, [
    llmProviders,
    isLoadingProviders,
    userName,
    user,
    isAdmin,
    isPlayground,
    isLoadingSettings,
  ]);

  const nextStep = useCallback(() => {
    if (state.currentStep === OnboardingStep.LlmSetup) {
      refreshProviderInfo();
      if (activeAgent) {
        refreshPersonaProviders();
      }
    }
    dispatch({ type: OnboardingActionType.NEXT_STEP });
  }, [state, refreshProviderInfo, refreshPersonaProviders, activeAgent]);

  const prevStep = useCallback(() => {
    dispatch({ type: OnboardingActionType.PREV_STEP });
  }, []);

  const goToStep = useCallback((step: OnboardingStep) => {
    dispatch({ type: OnboardingActionType.GO_TO_STEP, step });
  }, []);

  const updateData = useCallback((data: Partial<OnboardingData>) => {
    dispatch({ type: OnboardingActionType.UPDATE_DATA, payload: data });
  }, []);

  const setLoading = useCallback((isLoading: boolean) => {
    dispatch({ type: OnboardingActionType.SET_LOADING, isLoading });
  }, []);

  const setError = useCallback((error: string | undefined) => {
    dispatch({ type: OnboardingActionType.SET_ERROR, error });
  }, []);

  const reset = useCallback(() => {
    dispatch({ type: OnboardingActionType.RESET });
  }, []);

  return {
    state,
    actions: {
      nextStep,
      prevStep,
      goToStep,
      updateData,
      setLoading,
      setError,
      reset,
    },
    isLoading: isLoadingProviders || isLoadingSettings,
    hasProviders: hasLlmProviders,
    providersKnown: llmProviders !== undefined,
  };
}

interface UseShowOnboardingParams {
  activeAgent: MinimalAgent | undefined;
  isLoadingChatSessions: boolean;
  chatSessionsCount: number;
  userId: string | undefined;
}

export function useShowOnboarding({
  activeAgent,
  isLoadingChatSessions,
  chatSessionsCount,
  userId,
}: UseShowOnboardingParams) {
  const [showOnboarding, setShowOnboarding] = useState(false);
  // Keyed by user, so an account switch cannot carry one user's dismissal or
  // decision over to the next user.
  const [dismissedUserId, setDismissedUserId] = useState<string | undefined>(
    undefined
  );
  const onboardingDismissed =
    !DEBUG_FORCE_ONBOARDING &&
    userId !== undefined &&
    dismissedUserId === userId;
  // The user whose onboarding decision is final. Until it matches `userId`,
  // `showOnboarding` and `onboardingDismissed` can still change.
  const [resolvedUserId, setResolvedUserId] = useState<string | undefined>(
    undefined
  );
  const { isAdmin, user } = useUser();
  // Everyone sets a name: a user without one gets onboarding, in their own
  // sequence (members see only the name step).
  const needsName = !!user && !getUserAddressedName(user);

  useEffect(() => {
    if (userId !== undefined && readOnboardingCompleted(userId)) {
      setDismissedUserId(userId);
    }
  }, [userId]);

  const {
    state: onboardingState,
    actions: onboardingActions,
    isLoading: isLoadingOnboarding,
    hasProviders: hasAnyProvider,
    providersKnown,
  } = useOnboardingState(activeAgent);

  const isLoadingProviders = isLoadingOnboarding;

  // Track which user we've already evaluated onboarding for.
  // Re-check when userId changes (logout/login, account switching without full reload).
  const hasCheckedOnboardingForUserId = useRef<string | undefined>(undefined);

  // Evaluate onboarding once per user after data loads. A user without a
  // name always gets it. Otherwise only an admin does, when no LLM provider
  // is configured and they have no chat sessions yet.
  useEffect(() => {
    if (userId === undefined) return;

    if (DEBUG_FORCE_ONBOARDING) {
      if (isLoadingProviders || isLoadingChatSessions) return;
      if (hasCheckedOnboardingForUserId.current !== userId) {
        hasCheckedOnboardingForUserId.current = userId;
        setShowOnboarding(true);
        setResolvedUserId(userId);
      }
      return;
    }

    // If onboarding was previously dismissed, never show it again. Storage is
    // read here too: the effect above sets the state one render later.
    if (onboardingDismissed || readOnboardingCompleted(userId)) {
      hasCheckedOnboardingForUserId.current = userId;
      setShowOnboarding(false);
      setResolvedUserId(userId);
      return;
    }

    if (isLoadingProviders || isLoadingChatSessions) {
      return;
    }

    const hasSavedProgress = readOnboardingProgress(userId) !== null;

    // Only check once per user — but allow self-correction from true→false
    // when provider data arrives (e.g. after a transient fetch error).
    if (hasCheckedOnboardingForUserId.current === userId) {
      if (
        showOnboarding &&
        hasAnyProvider &&
        !needsName &&
        onboardingState.stepIndex === 0 &&
        !hasSavedProgress
      ) {
        setShowOnboarding(false);
      }
      return;
    }
    hasCheckedOnboardingForUserId.current = userId;
    setResolvedUserId(userId);

    if (hasSavedProgress || needsName) {
      setShowOnboarding(true);
      return;
    }

    if (chatSessionsCount > 0) {
      setShowOnboarding(false);
      return;
    }

    setShowOnboarding(isAdmin && hasAnyProvider === false);
  }, [
    needsName,
    isAdmin,
    isLoadingProviders,
    isLoadingChatSessions,
    hasAnyProvider,
    chatSessionsCount,
    userId,
    showOnboarding,
    onboardingDismissed,
    onboardingState.stepIndex,
  ]);

  // Save the step while onboarding is showing, so a return or a reload
  // resumes it, the intro included. Users who never see onboarding get
  // nothing saved. Only admins see the full flow, so only their progress is
  // saved. A failed provider request can show onboarding by mistake; nothing
  // is saved then, so the correction above can still hide it.
  // On a user switch, the first run still holds the previous user's step, so
  // it saves nothing.
  const progressUserIdRef = useRef(userId);
  useEffect(() => {
    if (progressUserIdRef.current !== userId) {
      progressUserIdRef.current = userId;
      return;
    }
    if (
      !showOnboarding ||
      !isAdmin ||
      userId === undefined ||
      isLoadingProviders ||
      !providersKnown
    ) {
      return;
    }
    // The correction above hides an intro shown by mistake, but this run
    // still sees it showing. Saving it would bring it back on a reload.
    if (
      hasAnyProvider &&
      !needsName &&
      onboardingState.stepIndex === 0 &&
      readOnboardingProgress(userId) === null
    ) {
      return;
    }
    writeOnboardingProgress(userId, onboardingState.currentStep);
  }, [
    showOnboarding,
    isAdmin,
    userId,
    onboardingState.currentStep,
    onboardingState.stepIndex,
    isLoadingProviders,
    providersKnown,
    hasAnyProvider,
    needsName,
  ]);

  const dismissOnboarding = useCallback(() => {
    if (userId === undefined) return;
    setShowOnboarding(false);
    setDismissedUserId(userId);
    // Clear first: a failed write below must not leave progress that brings
    // onboarding back.
    clearOnboardingProgress(userId);
    try {
      localStorage.setItem(getOnboardingCompletedKey(userId), "true");
    } catch {}
  }, [userId]);

  const hideOnboarding = dismissOnboarding;
  const finishOnboarding = dismissOnboarding;

  return {
    showOnboarding,
    onboardingDismissed,
    onboardingState,
    onboardingActions,
    isLoadingOnboarding,
    isOnboardingResolved: userId !== undefined && resolvedUserId === userId,
    hideOnboarding,
    finishOnboarding,
  };
}

/**
 * Whether the page keeps the onboarding layout. It holds until the panel has
 * animated out, so a finished flow leaves instead of snapping away. Pass
 * `onExited` to the panel's `Presence`.
 */
export function useOnboardingLayout(visible: boolean, isReady: boolean) {
  const [laidOut, setLaidOut] = useState(visible && isReady);
  // The page loader unmounts the panel with no exit, so `onExited` never
  // comes: the layout clears while the loader shows, visible or not.
  if (!isReady) {
    if (laidOut) setLaidOut(false);
  } else if (visible && !laidOut) {
    setLaidOut(true);
  }
  const onExited = useCallback(() => setLaidOut(false), []);
  return { laidOut, onExited };
}
