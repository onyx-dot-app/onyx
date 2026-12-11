import { redirect } from "@opal/navigation";

// The sidebar lists what the user has; this path opens the tab.
export default function Page() {
  redirect("/app/customize/integrations");
}
