import { redirect } from "@opal/navigation";
import type { Route } from "next";
import { unstable_noStore as noStore } from "next/cache";
import { requireAuth } from "@/lib/auth/svcSS";

export interface LayoutProps {
  children: React.ReactNode;
}

// A hosted page has the whole window: it is outside `/app`, so it gets no
// rail, sidebar or app header.
export default async function Layout({ children }: LayoutProps) {
  noStore();
  const authResult = await requireAuth({ signedIn: true });
  if (authResult.redirect) {
    // SAFETY: requireAuth gives a login or verification path of this app.
    redirect(authResult.redirect as Route);
  }
  return children;
}
