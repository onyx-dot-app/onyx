import { redirect } from "@opal/navigation";

// What the user has is the Your plugins page.
export default function Page() {
  redirect("/app/customize/plugins?section=yours");
}
