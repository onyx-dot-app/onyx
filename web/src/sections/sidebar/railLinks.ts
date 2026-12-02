import { useSyncExternalStore } from "react";
import type { Route } from "next";
import { type LinkProps, useNavigation } from "@opal/navigation";
import { useSidebarWindow, useWindowHomes } from "@/lib/sidebar/hooks";
import type { SidebarWindow } from "@/lib/sidebar/utils";
import {
  getServerWindowPlaces,
  getWindowPlaces,
  subscribeWindowPlaces,
} from "@/lib/sidebar/windowPlaces";

/**
 * Where a window's rail tab goes: the page the user last had in that window,
 * or the window's home while it is shown or has no such page.
 */
export function useRailLink(): (windowName: SidebarWindow) => LinkProps {
  const navigation = useNavigation();
  const activeWindow = useSidebarWindow();
  const homes = useWindowHomes();
  const places = useSyncExternalStore(
    subscribeWindowPlaces,
    getWindowPlaces,
    getServerWindowPlaces
  );
  return (windowName) => {
    const place = places[windowName];
    return activeWindow === windowName || !place
      ? homes[windowName]
      : // SAFETY: a place is a page of this app the user had open.
        navigation.linkTo(place as Route, { scroll: false });
  };
}
