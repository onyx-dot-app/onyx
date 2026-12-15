import { View } from "react-native";

import { cn } from "@/lib/utils";
// Leaf import (not the barrel) keeps this reanimated-free / unit-testable.
import { SidebarTab } from "@/components/sidebar/SidebarTab";
import type { SettingsTab } from "@/components/settings/interfaces";

interface SettingsTabNavProps {
  tabs: SettingsTab[];
  activeHref: string;
  className?: string;
}

function SettingsTabNav({ tabs, activeHref, className }: SettingsTabNavProps) {
  return (
    <View className={cn("flex-col px-8", className)}>
      {tabs.map((tab) => {
        const path =
          typeof tab.href === "string" ? tab.href : tab.href.pathname;
        return (
          <SidebarTab key={path} href={tab.href} selected={path === activeHref}>
            {tab.label}
          </SidebarTab>
        );
      })}
    </View>
  );
}

export { SettingsTabNav, type SettingsTabNavProps };
