import { useColorScheme } from "react-native";
import { varsDark, varsLight } from "@onyx-ai/shared/native";

export interface LogoInk {
  isDark: boolean;
  token: (name: string) => string;
}

export function useLogoInk(): LogoInk {
  const isDark = useColorScheme() === "dark";
  const vars = isDark ? varsDark : varsLight;
  return {
    isDark,
    token: (name: string) => vars[name] ?? "#000000",
  };
}
