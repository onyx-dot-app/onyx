import { redirect } from "@opal/navigation";

// What the user has is the Your integrations page.
export default function Page() {
  redirect("/app/customize/integrations?section=yours");
}
