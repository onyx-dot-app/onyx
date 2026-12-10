"use client";

import { InputHorizontal } from "@opal/layouts";
import { DropdownLoader } from "@opal/loaders";
import type { RichStr } from "@opal/types";
import SimpleModelSelector, {
  type SimpleModelSelectorProps,
} from "@/lib/languageModels/components/SimpleModelSelector";

export type DefaultModelRowProps<Nullable extends boolean = false> =
  SimpleModelSelectorProps<Nullable> & {
    title: string | RichStr;
    description: string | RichStr;
    /** The listing is not read yet: a loader stands in for the select. */
    loading?: boolean;
    /**
     * Why the row has no model to pick. The row is disabled and shows this
     * on hover.
     */
    unavailable?: string | RichStr;
    /** Error text under the row. */
    error?: string;
  };

/**
 * One default model setting: its title and description, and the select of
 * the models that it can use. Each such row has the same loading, disabled
 * and saving states. The select shows a save in progress when `onChange`
 * returns the save's promise.
 */
export default function DefaultModelRow<Nullable extends boolean = false>({
  title,
  description,
  loading = false,
  unavailable,
  error,
  disabled,
  ...select
}: DefaultModelRowProps<Nullable>) {
  const locked = disabled === true || unavailable !== undefined;
  return (
    <InputHorizontal
      title={title}
      description={description}
      error={error}
      withLabel
      fillInput
      disabled={locked}
      disabledTooltip={unavailable}
    >
      {loading ? (
        <DropdownLoader />
      ) : (
        <SimpleModelSelector<Nullable> {...select} disabled={locked} />
      )}
    </InputHorizontal>
  );
}
