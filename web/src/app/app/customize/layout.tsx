import type { Route } from "next";
import { unstable_noStore as noStore } from "next/cache";
import { redirect } from "@opal/navigation";
import { requireAuth } from "@/lib/auth/svcSS";

export default async function Layout({
  children,
}: {
  children: React.ReactNode;
}) {
  noStore();
  const authResult = await requireAuth({ signedIn: true });
  if (authResult.redirect) redirect(authResult.redirect as Route);
  return children;
}
