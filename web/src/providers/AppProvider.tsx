/**
 * AppProvider - Root Provider Composition
 *
 * This component serves as a centralized wrapper that composes all of the
 * application's context providers into a single component. It is rendered
 * at the root layout level (`app/layout.tsx`) and provides global state
 * and functionality to the entire application.
 *
 * All data is fetched client-side by individual providers via SWR hooks,
 * eliminating server-side data fetching from the root layout and preventing
 * RSC prefetch amplification.
 *
 * ## Provider Hierarchy (outermost to innermost)
 *
 * 1. **SettingsProvider** - Application settings and feature flags
 * 2. **UserProvider** - Current user authentication and profile
 * 3. **AppearancePreferencesProvider** - Applies the user's saved appearance preferences
 * 4. **AppBackgroundProvider** - App background image/URL based on user preferences
 * 5. **ProviderContextProvider** - LLM provider configuration
 * 6. **ModalProvider** - Global modal state management
 * 7. **SidebarStateProvider** - Sidebar open/closed state
 * 8. **QueryControllerProvider** - Search/Chat mode + query lifecycle
 * 9. **UnsavedChangesNavigationProvider** - Cross-layout navigation guards
 */

"use client";

import { DevMode } from "@/sections/dev/DevMode";
import { useState } from "react";
import Cookies from "js-cookie";
import { SalesPanelProvider } from "@/lib/playground-sales/providers";
import { UserProvider } from "@/providers/UserProvider";
import { ProviderContextProvider } from "@/components/chat/ProviderContext";
import { SettingsProvider } from "@/providers/SettingsProvider";
import { ModalProvider } from "@/components/context/ModalContext";
import { SidebarStateProvider, ToastProvider } from "@opal/layouts";
import { AppBackgroundProvider } from "@/providers/AppBackgroundProvider";
import { AppearancePreferencesProvider } from "@/providers/AppearancePreferencesProvider";
import { QueryControllerProvider } from "@/providers/QueryControllerProvider";
import {
  MEDIUM_BREAKPOINT_PX,
  NEXT_PUBLIC_INCLUDE_ERROR_POPUP_SUPPORT_LINK,
} from "@/lib/constants";
import { WideChatProvider } from "@/providers/WideChatProvider";
import { IncognitoProvider } from "@/providers/IncognitoProvider";
import { UnsavedChangesNavigationProvider } from "@/providers/UnsavedChangesNavigationProvider";

interface SidebarPersistenceProviderProps {
  children: React.ReactNode;
}

function SidebarPersistenceProvider({
  children,
}: SidebarPersistenceProviderProps) {
  const [defaultFolded] = useState(() => {
    if (typeof window === "undefined") return false;
    return (
      Cookies.get("sidebarIsToggled") === "true" ||
      localStorage.getItem("sidebarIsToggled") === "true"
    );
  });

  function handleFoldedChange(folded: boolean) {
    // An overlay sidebar folds and opens on its own; only the fold state
    // set at full width is the user's choice.
    if (window.innerWidth < MEDIUM_BREAKPOINT_PX) return;
    const value = folded.toString();
    Cookies.set("sidebarIsToggled", value, { expires: 365 });
    localStorage.setItem("sidebarIsToggled", value);
  }

  return (
    <SidebarStateProvider
      defaultFolded={defaultFolded}
      onFoldedChange={handleFoldedChange}
    >
      {children}
    </SidebarStateProvider>
  );
}

interface AppProviderProps {
  children: React.ReactNode;
}

export default function AppProvider({ children }: AppProviderProps) {
  return (
    <SettingsProvider>
      <UserProvider>
        <AppearancePreferencesProvider>
          <AppBackgroundProvider>
            <ProviderContextProvider>
              <ModalProvider>
                <SidebarPersistenceProvider>
                  <QueryControllerProvider>
                    <WideChatProvider>
                      <IncognitoProvider>
                        <UnsavedChangesNavigationProvider>
                          <ToastProvider
                            errorAppendix={
                              NEXT_PUBLIC_INCLUDE_ERROR_POPUP_SUPPORT_LINK
                                ? "Need help? Join our community at https://discord.gg/4NA5SbzrWb for support!"
                                : undefined
                            }
                          >
                            <SalesPanelProvider>
                              {process.env.NODE_ENV === "development" ? (
                                <DevMode>{children}</DevMode>
                              ) : (
                                children
                              )}
                            </SalesPanelProvider>
                          </ToastProvider>
                        </UnsavedChangesNavigationProvider>
                      </IncognitoProvider>
                    </WideChatProvider>
                  </QueryControllerProvider>
                </SidebarPersistenceProvider>
              </ModalProvider>
            </ProviderContextProvider>
          </AppBackgroundProvider>
        </AppearancePreferencesProvider>
      </UserProvider>
    </SettingsProvider>
  );
}
