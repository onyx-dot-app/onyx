"use client";

import { useReducer, useCallback, useEffect, useRef, useState } from "react";
import { onboardingReducer, initialState } from "@/lib/onboarding/reducer";
import {
  DEBUG_FORCE_ONBOARDING,
  STEP_CONFIG,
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
  // The playground picks the sequence, so wait for the settings.
  const roleSteps = onboardingSteps(isAdmin, isPlayground);
  if (!isLoadingSettings && state.steps !== roleSteps) {
    dispatch({ type: OnboardingActionType.SET_STEPS, steps: roleSteps });
  }

  // Initialize onboarding to the earliest incomplete step — runs once per user
  // after both user data and provider data have loaded.  After initialization,
  // user actions (Next / Prev / goToStep) drive navigation; the effect never
  // re-runs so it cannot override user-driven state (e.g. button active).
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- seeds the onboarding reducer once per user from the loaded providers and the step saved in localStorage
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
    dispatch({
      type: OnboardingActionType.UPDATE_DATA,
      payload: { llmProviders: (llmProviders ?? []).map((p) => p.provider) },
    });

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

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reads the completion flag from localStorage when the user changes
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
  } = useOnboardingState(activeAgent);

  const isLoadingProviders = isLoadingOnboarding;

  // Track which user we've already evaluated onboarding for.
  // Re-check when userId changes (logout/login, account switching without full reload).
  const hasCheckedOnboardingForUserId = useRef<string | undefined>(undefined);

  // Evaluate onboarding once per user after data loads. A user without a
  // name always gets it. Otherwise only an admin does, when no LLM provider
  // is configured and they have no chat sessions yet.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- decides once per user, after the provider and chat session fetches load, whether onboarding shows, reading the saved progress from localStorage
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

  // Save the step while onboarding is showing, so a return resumes it. Users
  // who never see onboarding get nothing saved, and neither does the pre-step:
  // only a started onboarding has progress to resume. Only admins see the
  // full flow, so only their progress is saved.
  // On a user switch, the first run still holds the previous user's step, so
  // it saves nothing.
  const progressUserIdRef = useRef(userId);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- writes the current onboarding step to localStorage
  useEffect(() => {
    if (progressUserIdRef.current !== userId) {
      progressUserIdRef.current = userId;
      return;
    }
    if (
      !showOnboarding ||
      !isAdmin ||
      userId === undefined ||
      onboardingState.currentStep === OnboardingStep.PreStep
    ) {
      return;
    }
    writeOnboardingProgress(userId, onboardingState.currentStep);
  }, [showOnboarding, isAdmin, userId, onboardingState.currentStep]);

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

interface UseOnboardingInputLockParams {
  /** The onboarding panel is on screen. */
  visible: boolean;
  /** The current agent has no provider to chat with. */
  noProvider: boolean;
  userId: string | undefined;
  stepIndex: number;
}

/**
 * Whether the onboarding steps keep the chat input disabled. A panel that first
 * shows without a provider locks the input through Connect LLM, even after a
 * provider is connected there. Held per user, so another account starts
 * unlocked.
 */
export function useOnboardingInputLock({
  visible,
  noProvider,
  userId,
  stepIndex,
}: UseOnboardingInputLockParams): boolean {
  const [lockedUserId, setLockedUserId] = useState<string | undefined>(
    undefined
  );
  if (visible && noProvider && userId !== undefined && lockedUserId !== userId)
    setLockedUserId(userId);
  return (
    visible &&
    userId !== undefined &&
    lockedUserId === userId &&
    stepIndex < STEP_CONFIG[OnboardingStep.OptionalSetup].index
  );
}
