import { redirect } from "@opal/navigation";

// What the user has is the Your skills page.
export default function Page() {
  redirect("/app/customize/skills?section=yours");
}
