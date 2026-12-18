import { useMemo, useEffect } from "react";
import { useOpalStrings } from "@opal/strings";
import { SelectOption } from "../types";

interface UseValidationProps {
  value: string;
  options: SelectOption[];
  strict: boolean;
  externalIsError?: boolean;
  onValidationError?: (errorMessage: string | null) => void;
}

interface ValidationResult {
  isValid: boolean;
  errorMessage: string | null;
}

/**
 * Handles validation logic for the ComboBox
 * Supports both external error state and internal strict mode validation
 * external error state has precedence over internal validation.When we have external error, internal error is
 * not displayed we need to display external error separately
 */
export function useValidation({
  value,
  options,
  strict,
  externalIsError,
  onValidationError,
}: UseValidationProps): ValidationResult {
  const strings = useOpalStrings();

  // Validation logic - use external error if provided, otherwise use internal validation
  const { isValid, errorMessage } = useMemo(() => {
    if (externalIsError !== undefined) {
      return { isValid: !externalIsError, errorMessage: null };
    }

    // Otherwise use internal validation. An empty closed set rejects any
    // committed value rather than accepting everything.
    if (!strict || !value) {
      return { isValid: true, errorMessage: null };
    }

    const isValidOption = options.some((opt) => opt.value === value);

    if (!isValidOption) {
      return {
        isValid: false,
        errorMessage: strings.selectInvalidOption,
      };
    }

    return { isValid: true, errorMessage: null };
  }, [externalIsError, strict, value, options, strings]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports the current validation result to the caller's form library
  useEffect(() => {
    onValidationError?.(errorMessage);
  }, [errorMessage, onValidationError]);

  return { isValid, errorMessage };
}
