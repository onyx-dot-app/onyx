import { redirect } from "@opal/navigation";
import type { Route } from "next";
import { requireAdminAuth } from "@/lib/auth/svcSS";
import AdminChrome from "@/layouts/chromes/AdminChrome";

export interface AdminSSChromeProps {
  children: React.ReactNode;
}

export default async function AdminSSChrome({ children }: AdminSSChromeProps) {
  const authResult = await requireAdminAuth();

  if (authResult.redirect) {
    return redirect(authResult.redirect as Route);
  }

  return (
    <AdminChrome
      initialAdminCapabilities={authResult.user?.admin_capabilities ?? []}
    >
      {children}
    </AdminChrome>
  );
}
