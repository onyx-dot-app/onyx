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

  // Seed the client gate so a cold deep-link doesn't self-redirect before /api/me loads.
  return (
    <AdminChrome
      initialAdminCapabilities={authResult.user?.admin_capabilities ?? []}
    >
      {children}
    </AdminChrome>
  );
}
