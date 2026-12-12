"use client";

import React, { useCallback, useState } from "react";
import { handleEnterPress, useEscapePress } from "@/lib/typingUtils";
import { UNNAMED_CHAT } from "@/lib/constants";
import { cn } from "@opal/utils";

interface ButtonRenamingProps {
  initialName: string | null;
  onRename: (newName: string) => Promise<void>;
  onClose: () => void;
  className?: string;
}

export default function ButtonRenaming({
  initialName,
  onRename,
  onClose,
  className,
}: ButtonRenamingProps) {
  const [renamingValue, setRenamingValue] = useState(
    initialName || UNNAMED_CHAT
  );

  // Focus the field with the whole name selected, so typing replaces it.
  const focusAndSelect = useCallback((element: HTMLInputElement | null) => {
    if (!element) return;
    element.focus();
    element.select();
  }, []);

  useEscapePress(onClose, true);

  async function submitRename() {
    const newName = renamingValue.trim();
    if (newName === "" || newName === initialName) {
      onClose();
      return;
    }

    onClose();

    // Proceed with the rename operation after closing
    try {
      await onRename(newName);
    } catch (error) {
      console.error("Failed to rename:", error);
    }
  }

  return (
    <input
      onBlur={onClose}
      value={renamingValue}
      className={cn(
        // Edits the name in place, the text where the name was: px-[2px]
        // matches Opal Text's inset.
        "w-full resize-none overflow-x-hidden overflow-y-hidden whitespace-nowrap no-scrollbar bg-transparent px-[2px] font-main-ui-body text-text-04 outline-none",
        className
      )}
      onChange={(event) => setRenamingValue(event.target.value)}
      onKeyDown={handleEnterPress(() => submitRename())}
      ref={focusAndSelect}
    />
  );
}
