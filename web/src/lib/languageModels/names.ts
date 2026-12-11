import type { ModelConfiguration } from "@/lib/languageModels/types";

type ModelNames = Pick<
  ModelConfiguration,
  "name" | "display_name" | "starter_display_name"
>;

/** The title a model shows: the admin's name, else its suggested name, else
 *  its true `name`. */
export function modelTitle(model: ModelNames): string {
  return model.display_name || model.starter_display_name || model.name;
}

/** The line under a model's title: its true `name` when the title is another
 *  name, else nothing. */
export function modelSubtitle(model: ModelNames): string | undefined {
  return modelTitle(model) !== model.name ? model.name : undefined;
}
