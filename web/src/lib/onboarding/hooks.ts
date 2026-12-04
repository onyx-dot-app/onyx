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
import { STEP_CONFIG, STEP_NAVIGATION } from "@/lib/onboarding/constants";
import {
  OnboardingActions,
  OnboardingActionType,
  OnboardingData,
  OnboardingState,
  OnboardingStep,
} from "@/lib/onboarding/types";
import {
  getUserAddressedName,
  updateUserPersonalization,
} from "@/lib/users/svc";
import { useUser } from "@/providers/UserProvider";
import { MinimalAgent } from "@/lib/agents/types";
import type { UserPersonalization } from "@/lib/types";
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

// Storage is only written by these hooks, which also keep what they write in
// state.
function subscribeToNothing(): () => void {
  return () => {};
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
  const { user, refreshUser } = useUser();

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
  // Decided once per user: the first save gives the user a full name, and
  // later edits in this flow must keep filling it.
  const [fillsFullName, setFillsFullName] = useState<{
    userId: string;
    fills: boolean;
  } | null>(null);
  if (user && fillsFullName?.userId !== user.id) {
    setFillsFullName({ userId: user.id, fills: !user.personalization?.name });
  }
  const fillsFullNameForUser = fillsFullName?.fills ?? false;

  const nameUpdateTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(
    null
  );
  const [initializedForUserId, setInitializedForUserId] = useState<
    string | undefined
  >(undefined);

  // Initialize onboarding to the earliest incomplete step, once per user
  // after both user data and provider data have loaded. After initialization,
  // user actions (Next / Prev / goToStep) drive navigation, so this never
  // overrides user-driven state (e.g. button active). SWR reports loading on
  // the server and during hydration, so storage is read only after it.
  if (
    !isLoadingProviders &&
    // A failed provider request leaves no list; resuming then would treat
    // a connected provider as missing.
    llmProviders !== undefined &&
    user &&
    initializedForUserId !== user.id
  ) {
    setInitializedForUserId(user.id);
    initializeOnboarding(user.id);
  }

  function initializeOnboarding(userId: string) {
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
    // done. Otherwise, fall through to the earliest incomplete step.
    const savedStep = readOnboardingProgress(userId);
    const furthestReachable = !userName
      ? OnboardingStep.Name
      : !hasLlmProviders
        ? OnboardingStep.LlmSetup
        : OnboardingStep.PostStep;
    if (
      savedStep !== null &&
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
      return;
    }

    // Determine the earliest incomplete step
    // Name step is incomplete if userName is not set
    if (!userName) {
      // Stay at the pre-step (no dispatch needed, this is the initial state)
      return;
    }

    // LlmSetup step is incomplete if no LLM providers are configured
    if (!hasLlmProviders) {
      dispatch({
        type: OnboardingActionType.SET_BUTTON_ACTIVE,
        isButtonActive: false,
      });
      dispatch({
        type: OnboardingActionType.GO_TO_STEP,
        step: OnboardingStep.LlmSetup,
      });
      return;
    }

    // The required steps are done - go to the optional setup step
    dispatch({
      type: OnboardingActionType.SET_BUTTON_ACTIVE,
      isButtonActive: true,
    });
    dispatch({
      type: OnboardingActionType.GO_TO_STEP,
      step: OnboardingStep.OptionalSetup,
    });
  }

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
    const target = STEP_NAVIGATION[state.currentStep].prev;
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

  const updateName = useCallback(
    (name: string) => {
      dispatch({
        type: OnboardingActionType.UPDATE_DATA,
        payload: { userName: name },
      });

      if (nameUpdateTimeoutRef.current) {
        clearTimeout(nameUpdateTimeoutRef.current);
      }

      if (name === "") {
        dispatch({
          type: OnboardingActionType.SET_BUTTON_ACTIVE,
          isButtonActive: false,
        });
      } else {
        dispatch({
          type: OnboardingActionType.SET_BUTTON_ACTIVE,
          isButtonActive: true,
        });
      }

      nameUpdateTimeoutRef.current = setTimeout(async () => {
        try {
          const personalization: Partial<UserPersonalization> = {
            preferred_name: name,
          };
          // Admin views, search and sharing show the full name, so
          // onboarding fills it when the user has none.
          if (fillsFullNameForUser) personalization.name = name;
          const response = await updateUserPersonalization(personalization);
          if (!response.ok) {
            throw new Error(`Saving the name failed: ${response.status}`);
          }
          await refreshUser();
        } catch (_e) {
          dispatch({
            type: OnboardingActionType.SET_BUTTON_ACTIVE,
            isButtonActive: false,
          });
          console.error("Error updating user name:", _e);
        } finally {
          nameUpdateTimeoutRef.current = null;
        }
      }, 500);
    },
    [refreshUser, fillsFullNameForUser]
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

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the pending name update timer on unmount
  useEffect(() => {
    return () => {
      if (nameUpdateTimeoutRef.current) {
        clearTimeout(nameUpdateTimeoutRef.current);
      }
    };
  }, []);

  return {
    state,
    actions: {
      nextStep,
      prevStep,
      goToStep,
      setButtonActive,
      updateName,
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
    userId !== undefined && (dismissedUserId === userId || storedDismissed);
  // The user whose onboarding decision is final. Until it matches `userId`,
  // `showOnboarding` and `onboardingDismissed` can still change.
  const [resolvedUserId, setResolvedUserId] = useState<string | undefined>(
    undefined
  );
  const { isAdmin } = useUser();

  // Initialize onboarding state — single source of truth for provider data
  const {
    state: onboardingState,
    actions: onboardingActions,
    isLoading: isLoadingOnboarding,
    hasProviders: hasAnyProvider,
  } = useOnboardingState(activeAgent);

  const isLoadingProviders = isLoadingOnboarding;

  // The user onboarding was evaluated for. Re-checked when userId changes
  // (logout/login, account switching without full reload).
  const [checkedUserId, setCheckedUserId] = useState<string | undefined>(
    undefined
  );

  // Evaluate onboarding once per user after data loads. Show onboarding only
  // if no LLM providers are configured, and skip it entirely if the user has
  // chat sessions. SWR reports loading on the server and during hydration,
  // so storage is read only after it.
  if (userId !== undefined) {
    if (onboardingDismissed) {
      // Once dismissed, onboarding never shows again.
      if (checkedUserId !== userId) setCheckedUserId(userId);
      if (showOnboarding) setShowOnboarding(false);
      if (resolvedUserId !== userId) setResolvedUserId(userId);
    } else if (!isLoadingProviders && !isLoadingChatSessions) {
      // Onboarding left mid-way comes back, even once a provider exists.
      const hasSavedProgress = readOnboardingProgress(userId) !== null;
      if (checkedUserId === userId) {
        // Checked once per user, but self-corrects from true to false when
        // provider data arrives (e.g. after a transient fetch error).
        if (
          showOnboarding &&
          hasAnyProvider &&
          onboardingState.stepIndex === 0 &&
          !hasSavedProgress
        ) {
          setShowOnboarding(false);
        }
      } else {
        setCheckedUserId(userId);
        setResolvedUserId(userId);
        setShowOnboarding(
          hasSavedProgress || (chatSessionsCount === 0 && !hasAnyProvider)
        );
      }
    }
  }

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
