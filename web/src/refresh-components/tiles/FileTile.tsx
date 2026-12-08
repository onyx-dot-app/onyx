import type { FunctionComponent } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { cn, clickOnKeyDown } from "@opal/utils";
import { SvgMaximize2, SvgTextLines, SvgX } from "@opal/icons";
import type { IconProps } from "@opal/types";
import { Hoverable } from "@opal/core";
import { noProp } from "@/lib/utils";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export type FileTileState = "default" | "processing" | "disabled";

interface FileTileProps {
  title?: string;
  description?: string;
  icon?: FunctionComponent<IconProps>;
  onRemove?: () => void;
  onOpen?: () => void;
  state?: FileTileState;
}

// ---------------------------------------------------------------------------
// RemoveButton (internal)
// ---------------------------------------------------------------------------

interface RemoveButtonProps {
  onRemove: () => void;
}

function RemoveButton({ onRemove }: RemoveButtonProps) {
  const t = useTranslations("common.fileTile");
  return (
    <div
      className={cn(
        "absolute -start-1 -top-1 z-10",
        "pointer-events-none focus-within:pointer-events-auto"
      )}
    >
      <Hoverable.Item group="fileTile" variant="appear-on-hover">
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onRemove();
          }}
          title={t("removeButton.label")}
          aria-label={t("removeButton.label")}
          className={cn(
            "h-4 w-4",
            "flex items-center justify-center",
            "rounded-full bg-theme-primary-05 text-text-inverted-05",
            "pointer-events-auto"
          )}
        >
          <SvgX size={10} />
        </button>
      </Hoverable.Item>
    </div>
  );
}

// ---------------------------------------------------------------------------
// FileTile
// ---------------------------------------------------------------------------

export default function FileTile({
  title,
  description,
  icon,
  onRemove,
  onOpen,
  state = "default",
}: FileTileProps) {
  const t = useTranslations("common.fileTile");
  const Icon = icon ?? SvgTextLines;
  const isMuted = state === "processing" || state === "disabled";
  const canOpen = !!onOpen && state !== "disabled";

  const tileClassName = cn(
    // One size for every tile, so a row of tiles lines up.
    "relative w-60 max-w-full h-full",
    "border rounded-12 p-1",
    "flex flex-row items-center",
    "transition-colors duration-150",
    // Outer container bg + border per state
    isMuted
      ? "bg-background-neutral-02 border-border-01"
      : "bg-background-tint-00 border-border-01",
    // Hover overrides (disabled gets none)
    state !== "disabled" && "hover:border-border-02",
    state === "default" && "hover:bg-background-tint-02",
    // Clickable cursor when onOpen is provided and not disabled
    onOpen && state !== "disabled" && "cursor-pointer"
  );

  const tileBody = (
    <>
      {onRemove && <RemoveButton onRemove={onRemove} />}

      <div
        className={cn(
          "shrink-0 h-9 w-9 rounded-08",
          "flex items-center justify-center",
          isMuted ? "bg-background-neutral-03" : "bg-background-tint-01"
        )}
      >
        <Icon
          size={16}
          className={cn(isMuted ? "stroke-text-01" : "stroke-text-02")}
        />
      </div>

      {(title || description || onOpen) && (
        <div className="min-w-0 flex ps-1 w-full justify-between h-full">
          {isMuted ? (
            <div className="flex flex-col min-w-0">
              {title && (
                <div
                  className={cn(
                    "text-text-02",
                    state === "processing" && "hover:text-text-03"
                  )}
                >
                  <Text
                    maxLines={1}
                    overflowTooltip
                    as="p"
                    font="secondary-action"
                    color="inherit"
                  >
                    {title}
                  </Text>
                </div>
              )}
              {description && (
                <div
                  className={cn(
                    "text-text-02",
                    state === "processing" && "hover:text-text-03"
                  )}
                >
                  <Text
                    font="secondary-body"
                    color="inherit"
                    maxLines={1}
                    overflowTooltip
                  >
                    {description}
                  </Text>
                </div>
              )}
            </div>
          ) : (
            <div className="flex flex-col min-w-0">
              {title && (
                <Text
                  maxLines={1}
                  overflowTooltip
                  as="p"
                  font="secondary-action"
                  color="text-04"
                >
                  {title}
                </Text>
              )}
              {description && (
                <Text
                  font="secondary-body"
                  color="text-03"
                  maxLines={1}
                  overflowTooltip
                >
                  {description}
                </Text>
              )}
            </div>
          )}
          {onOpen && (
            <div className="h-full">
              <Button
                size="xs"
                prominence="internal"
                icon={SvgMaximize2}
                onClick={noProp(onOpen)}
              />
            </div>
          )}
        </div>
      )}
    </>
  );

  return (
    <Hoverable.Root group="fileTile" width="fit">
      {canOpen ? (
        // The tile holds its own remove and open buttons, so it stays a div
        // with button semantics rather than a <button> wrapping a <button>.
        <div
          role="button"
          tabIndex={0}
          aria-label={t("open.ariaLabel", {
            title: title ?? t("file.fallback"),
          })}
          onKeyDown={clickOnKeyDown(onOpen)}
          onClick={() => onOpen()}
          className={tileClassName}
        >
          {tileBody}
        </div>
      ) : (
        <div className={tileClassName}>{tileBody}</div>
      )}
    </Hoverable.Root>
  );
}
