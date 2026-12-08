"use client";

import {
  useReducer,
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { onboardingReducer, initialState } from "@/lib/onboarding/reducer";
import {
  DEBUG_FORCE_ONBOARDING,
  STEP_CONFIG,
  onboardingSteps,
  prevStepIn,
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
  } catch {
    // Storage can be unavailable; the step just is not resumed later.
  }
}

// Storage is only written by these hooks, which also keep what they write in
// state.
function subscribeToNothing(): () => void {
  return () => {};
}

function clearOnboardingProgress(userId: string): void {
  try {
    localStorage.removeItem(getOnboardingProgressKey(userId));
  } catch {
    // Storage can be unavailable; nothing to clear then.
  }
}

function useOnboardingState(activeAgent?: MinimalAgent): {
  state: OnboardingState;
  actions: OnboardingActions;
  isLoading: boolean;
  hasProviders: boolean;
} {
  const [state, dispatch] = useReducer(onboardingReducer, initialState);
  const { user, isAdmin } = useUser();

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
  const roleSteps = onboardingSteps(isAdmin);
  if (state.steps !== roleSteps) {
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
      // A failed provider request leaves no list; resuming then would treat
      // a connected provider as missing.
      llmProviders === undefined ||
      !user ||
      hasInitializedForUserRef.current === user.id
    ) {
      return;
    }
    hasInitializedForUserRef.current = user.id;
    const steps = onboardingSteps(isAdmin);

    // Pre-populate state with existing data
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

    // Resume where the user left off, as long as every earlier step is still
    // done.
    const savedStep = readOnboardingProgress(user.id);
    const furthestReachable = !userName
      ? OnboardingStep.Name
      : !hasLlmProviders
        ? OnboardingStep.LlmSetup
        : OnboardingStep.PostStep;
    if (
      savedStep !== null &&
      steps.includes(savedStep) &&
      STEP_CONFIG[savedStep].index <= STEP_CONFIG[furthestReachable].index
    ) {
      dispatch({
        type: OnboardingActionType.SET_BUTTON_ACTIVE,
        isButtonActive:
          savedStep === OnboardingStep.Name
            ? !!userName
            : savedStep === OnboardingStep.LlmSetup
              ? hasLlmProviders
              : true,
      });
      dispatch({ type: OnboardingActionType.GO_TO_STEP, step: savedStep });
    }
    // Otherwise the flow starts at its first step: no step is skipped, even
    // one that is already done.
  }, [
    llmProviders,
    isLoadingProviders,
    userName,
    hasLlmProviders,
    user,
    isAdmin,
  ]);

  const nextStep = useCallback(() => {
    dispatch({
      type: OnboardingActionType.SET_BUTTON_ACTIVE,
      isButtonActive: false,
    });

    // A name already filled in (saved earlier or typed before) lets the
    // Name step continue without another keystroke.
    if (state.currentStep === OnboardingStep.PreStep) {
      dispatch({
        type: OnboardingActionType.SET_BUTTON_ACTIVE,
        isButtonActive: !!state.data.userName?.trim(),
      });
    }

    if (state.currentStep === OnboardingStep.Name) {
      const hasProviders = (state.data.llmProviders?.length ?? 0) > 0;
      if (hasProviders) {
        dispatch({
          type: OnboardingActionType.SET_BUTTON_ACTIVE,
          isButtonActive: true,
        });
      } else {
        dispatch({
          type: OnboardingActionType.SET_BUTTON_ACTIVE,
          isButtonActive: false,
        });
      }
    }

    if (state.currentStep === OnboardingStep.LlmSetup) {
      refreshProviderInfo();
      if (activeAgent) {
        refreshPersonaProviders();
      }
    }
    dispatch({ type: OnboardingActionType.NEXT_STEP });
  }, [state, refreshProviderInfo, refreshPersonaProviders, activeAgent]);

  const prevStep = useCallback(() => {
    // The step landed on decides whether Next can be pressed there.
    const target = prevStepIn(state.steps, state.currentStep);
    if (target !== undefined) {
      const isActive =
        target === OnboardingStep.Name
          ? !!state.data.userName?.trim()
          : target === OnboardingStep.LlmSetup
            ? (state.data.llmProviders?.length ?? 0) > 0
            : true;
      dispatch({
        type: OnboardingActionType.SET_BUTTON_ACTIVE,
        isButtonActive: isActive,
      });
    }
    dispatch({ type: OnboardingActionType.PREV_STEP });
  }, [state]);

  const goToStep = useCallback(
    (step: OnboardingStep) => {
      const hasProviders = (state.data.llmProviders?.length ?? 0) > 0;
      if (step === OnboardingStep.LlmSetup && hasProviders) {
        dispatch({
          type: OnboardingActionType.SET_BUTTON_ACTIVE,
          isButtonActive: true,
        });
      } else if (step === OnboardingStep.LlmSetup) {
        dispatch({
          type: OnboardingActionType.SET_BUTTON_ACTIVE,
          isButtonActive: false,
        });
      }
      dispatch({ type: OnboardingActionType.GO_TO_STEP, step });
    },
    [state]
  );

  const updateData = useCallback((data: Partial<OnboardingData>) => {
    dispatch({ type: OnboardingActionType.UPDATE_DATA, payload: data });
  }, []);

  const setLoading = useCallback((isLoading: boolean) => {
    dispatch({ type: OnboardingActionType.SET_LOADING, isLoading });
  }, []);

  const setButtonActive = useCallback((active: boolean) => {
    dispatch({
      type: OnboardingActionType.SET_BUTTON_ACTIVE,
      isButtonActive: active,
    });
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
      setButtonActive,
      updateData,
      setLoading,
      setError,
      reset,
    },
    isLoading: isLoadingProviders,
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
  // Storage is read after hydration: the server snapshot is false.
  const storedDismissed = useSyncExternalStore(
    subscribeToNothing,
    () => userId !== undefined && readOnboardingCompleted(userId),
    () => false
  );
  const onboardingDismissed =
    !DEBUG_FORCE_ONBOARDING &&
    userId !== undefined &&
    (dismissedUserId === userId || storedDismissed);
  // The user whose onboarding decision is final. Until it matches `userId`,
  // `showOnboarding` and `onboardingDismissed` can still change.
  const [resolvedUserId, setResolvedUserId] = useState<string | undefined>(
    undefined
  );
  const { isAdmin, user } = useUser();
  // Everyone sets a name: a user without one gets onboarding, in their own
  // sequence (members see only the name step).
  const needsName = !!user && !getUserAddressedName(user);

  // Initialize onboarding state — single source of truth for provider data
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

    // Debugging: show it once per user, whatever the user has done.
    if (DEBUG_FORCE_ONBOARDING) {
      if (isLoadingProviders || isLoadingChatSessions) return;
      if (hasCheckedOnboardingForUserId.current !== userId) {
        hasCheckedOnboardingForUserId.current = userId;
        setShowOnboarding(true);
        setResolvedUserId(userId);
      }
      return;
    }

    // If onboarding was previously dismissed, never show it again.
    if (onboardingDismissed) {
      hasCheckedOnboardingForUserId.current = userId;
      setShowOnboarding(false);
      setResolvedUserId(userId);
      return;
    }

    // Wait for data to load
    if (isLoadingProviders || isLoadingChatSessions) {
      return;
    }

    // Onboarding left mid-way comes back, even once a provider exists.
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

    // Skip onboarding if user has any chat sessions
    if (chatSessionsCount > 0) {
      setShowOnboarding(false);
      return;
    }

    // Show onboarding if no LLM providers are configured.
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
    } catch {
      // Storage can be unavailable; onboarding stays dismissed for this visit.
    }
  }, [userId]);

  const hideOnboarding = dismissOnboarding;
  const finishOnboarding = dismissOnboarding;

  return {
    showOnboarding,
    onboardingDismissed,
    onboardingState,
    onboardingActions,
    isLoadingOnboarding,
    // The onboarding decision for the current user is final: the user is
    // known, and either onboarding was dismissed or the provider and chat
    // session requests have settled.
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
