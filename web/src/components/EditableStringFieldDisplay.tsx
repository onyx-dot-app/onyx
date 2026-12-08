import { SvgEdit } from "@opal/icons";
import { Button } from "@opal/components";
import { useTranslations } from "next-intl";
import { useRef, useState } from "react";
import { useClickOutside, useFocusOnMount } from "@opal/hooks";
import { Input } from "@/components/ui/input";
import { cn } from "@opal/utils";
import { SvgCheck, SvgX } from "@opal/icons";
interface EditableStringFieldDisplayProps {
  value: string;
  isEditable: boolean;
  onUpdate: (newValue: string) => Promise<void>;
  textClassName?: string;
  scale?: number;
}

export function EditableStringFieldDisplay({
  value,
  isEditable,
  onUpdate,
  textClassName,
  scale = 1,
}: EditableStringFieldDisplayProps) {
  const t = useTranslations("common.editable");
  const [isEditing, setIsEditing] = useState(false);
  const [editableValue, setEditableValue] = useState(value);
  const focusInputRef = useFocusOnMount<HTMLInputElement>();
  const containerRef = useRef<HTMLDivElement>(null);

  const handleValueChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setEditableValue(e.target.value);
  };

  const handleUpdate = async () => {
    await onUpdate(editableValue);
    setIsEditing(false);
  };

  const resetEditing = () => {
    setIsEditing(false);
    setEditableValue(value);
  };

  useClickOutside(containerRef, resetEditing, isEditing);

  const handleKeyDown = (
    e: React.KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>
  ) => {
    if (e.key === "Enter") {
      handleUpdate();
    }
  };

  const displayClassName = cn(
    textClassName,
    "text-3xl font-bold text-text-800",
    "user-text",
    isEditable && "cursor-pointer"
  );

  return (
    <div ref={containerRef} className={"flex items-center"}>
      {isEditing && (
        <Input
          ref={focusInputRef}
          type="text"
          value={editableValue}
          onChange={handleValueChange}
          onKeyDown={handleKeyDown}
          className={cn(
            textClassName,
            "text-3xl font-bold text-text-800",
            "user-text",
            "block"
          )}
          style={{ fontSize: `${scale}rem` }}
        />
      )}
      {!isEditing &&
        (isEditable ? (
          <button
            type="button"
            onClick={() => setIsEditing(true)}
            className={displayClassName}
            style={{ fontSize: `${scale}rem` }}
          >
            {value}
          </button>
        ) : (
          <span
            className={displayClassName}
            style={{ fontSize: `${scale}rem` }}
          >
            {value}
          </span>
        ))}
      {isEditing && isEditable ? (
        <>
          <div className={cn("flex", "flex-row", "gap-2", "ps-2")}>
            <Button
              onClick={handleUpdate}
              prominence="internal"
              size="sm"
              icon={SvgCheck}
            />
            <Button
              onClick={resetEditing}
              prominence="internal"
              size="sm"
              icon={SvgX}
            />
          </div>
        </>
      ) : (
        isEditable && (
          <button
            type="button"
            onClick={() => setIsEditing(true)}
            aria-label={t("rename.ariaLabel")}
            className="group flex cursor-pointer"
            style={{ fontSize: `${scale}rem` }}
          >
            <SvgEdit className="visible ms-2" size={12 * scale} />
          </button>
        )
      )}
    </div>
  );
}
