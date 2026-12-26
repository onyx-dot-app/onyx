"use client";

import { useEffect } from "react";
import { useNavigation } from "@opal/navigation";
import { useForgetGonePlace } from "@/lib/sidebar/hooks";

/** A URL that matches nothing, or an item a route did not find. The rail
 * forgets it as its window's place, then the user goes to sign in, which
 * sends a signed-in user on to the app. */
export default function NotFound() {
  const navigation = useNavigation();
  useForgetGonePlace(true);
  useEffect(() => {
    navigation.go("/auth/login", { replace: true });
  }, [navigation]);
  return null;
}
