"use client";

import { useRef, useState, type ReactElement } from "react";
import { useTranslations } from "next-intl";
import { Dropdown } from "@opal/components";
import { SvgImage } from "@opal/icons";
import CustomAgentAvatar, {
  agentAvatarIconMap,
} from "@/refresh-components/avatars/CustomAgentAvatar";
import SquareButton from "@/refresh-components/buttons/SquareButton";

interface AgentAvatarPickerProps {
  /** The agent's name, for the default avatar of its initials. */
  name: string;
  iconName: string | null;
  /** An uploaded image is the avatar now, so no icon shows as picked. */
  hasImage: boolean;
  /** Uploads the file; resolves to whether it worked, which closes the list. */
  onUpload: (file: File) => Promise<boolean>;
  /** null picks the default avatar. */
  onPickIcon: (iconName: string | null) => void;
  /** The control that opens the list. It takes a ref, as a button does. */
  children: ReactElement;
}

/** The agent avatar list: upload an image, or pick the default or an icon. */
export default function AgentAvatarPicker({
  name,
  iconName,
  hasImage,
  onUpload,
  onPickIcon,
  children,
}: AgentAvatarPickerProps) {
  const t = useTranslations("agents");
  const [open, setOpen] = useState(false);
  const iconGridRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  async function handleFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    // The same file can be picked again later.
    event.target.value = "";
    if (file && (await onUpload(file))) setOpen(false);
  }

  function pick(next: string | null) {
    onPickIcon(next);
    setOpen(false);
  }

  return (
    <>
      {/* oxlint-disable-next-line react/forbid-elements -- the hidden picker behind Upload Image; Opal's InputImage owns a whole crop flow and has no icon list */}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        onChange={handleFile}
        className="hidden"
      />
      <Dropdown open={open} onOpenChange={setOpen}>
        <Dropdown.Trigger asChild>{children}</Dropdown.Trigger>
        <Dropdown.Data
          label={t("editor.avatar.edit.label")}
          items={[
            {
              kind: "action",
              id: "upload-image",
              icon: SvgImage,
              title: t("editor.avatar.uploadImage.label"),
              onSelect: () => fileInputRef.current?.click(),
            },
            {
              kind: "group",
              items: [
                // The icon grid is one row with its own controls; a pick
                // closes the list itself.
                {
                  kind: "custom",
                  id: "icon-grid",
                  keepOpen: true,
                  // ArrowRight steps into the grid; its buttons take the
                  // keyboard from there.
                  onSecondary: () =>
                    iconGridRef.current?.querySelector("button")?.focus(),
                  render: ({ props }) => (
                    <div
                      {...props}
                      role="menuitem"
                      tabIndex={-1}
                      ref={iconGridRef}
                      // oxlint-disable-next-line opal/no-layout-div -- a fixed four-column icon grid inside a menu row; CardGrid's columns grow with its width
                      className="grid grid-cols-4 gap-1"
                      // Escape from a focused icon closes the list.
                      onKeyDown={(event) => {
                        if (event.key === "Escape") setOpen(false);
                      }}
                    >
                      <SquareButton
                        key="default-icon"
                        aria-label={t("editor.avatar.default.label")}
                        icon={() => <CustomAgentAvatar name={name} size={30} />}
                        onClick={() => pick(null)}
                        transient={!hasImage && iconName === null}
                      />
                      {Object.keys(agentAvatarIconMap).map((option) => (
                        <SquareButton
                          key={option}
                          aria-label={option}
                          onClick={() => pick(option)}
                          icon={() => (
                            <CustomAgentAvatar iconName={option} size={30} />
                          )}
                          transient={iconName === option}
                        />
                      ))}
                    </div>
                  ),
                },
              ],
            },
          ]}
        />
      </Dropdown>
    </>
  );
}
