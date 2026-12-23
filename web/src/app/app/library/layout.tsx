import { unstable_noStore as noStore } from "next/cache";
import { redirect } from "@opal/navigation";
import { fetchStandardSettingsSS } from "@/lib/settings/svcSS";
import { LibraryShell } from "@/sections/library/LibraryShell";

export interface LayoutProps {
  children: React.ReactNode;
}

export default async function Layout({ children }: LayoutProps) {
  noStore();
  const settings = await fetchStandardSettingsSS();
  if (!settings?.library_enabled) redirect("/app");
  return <LibraryShell>{children}</LibraryShell>;
}
