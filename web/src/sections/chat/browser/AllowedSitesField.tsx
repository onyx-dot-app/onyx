"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { InputTypeInTag, type TagItem } from "@opal/components";
import { InputVertical } from "@opal/layouts";
import { SvgGlobe } from "@opal/icons";

interface AllowedSitesFieldProps {
  title: string;
  description: string;
  /** Site origins, such as `https://mail.example`. */
  sites: string[];
  onChange: (sites: string[]) => void;
  disabled?: boolean;
}

/** The origin of a typed site, as the server stores it; null when the text
 *  is not a web address. A site without a scheme is https. */
function siteOrigin(text: string): string | null {
  const value = text.trim();
  if (!value) return null;
  try {
    const url = new URL(
      /^[a-z][a-z0-9+.-]*:\/\//i.test(value) ? value : `https://${value}`
    );
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    if (!url.hostname.includes(".") && url.hostname !== "localhost")
      return null;
    return url.origin;
  } catch {
    return null;
  }
}

/** The sandbox browser sites that the agent uses without asking. The user
 *  types a site and presses Enter; each site is a tag. */
export default function AllowedSitesField({
  title,
  description,
  sites,
  onChange,
  disabled = false,
}: AllowedSitesFieldProps) {
  const t = useTranslations("chat.browser.allowedSites");
  const [draft, setDraft] = useState("");
  const [invalid, setInvalid] = useState(false);

  const tags: TagItem[] = sites.map((site) => ({
    id: site,
    label: site.startsWith("https://") ? site.slice("https://".length) : site,
    icon: SvgGlobe,
  }));

  return (
    <InputVertical
      title={title}
      description={description}
      error={invalid ? t("invalid") : undefined}
    >
      <InputTypeInTag
        tags={tags}
        value={draft}
        onChange={(value) => {
          setDraft(value);
          setInvalid(false);
        }}
        onAdd={(value) => {
          const origin = siteOrigin(value);
          if (origin === null) {
            setInvalid(true);
            return;
          }
          if (!sites.includes(origin)) onChange([...sites, origin].sort());
          setDraft("");
        }}
        onRemoveTag={(site) => onChange(sites.filter((kept) => kept !== site))}
        placeholder={t("placeholder")}
        variant={invalid ? "error" : "primary"}
        disabled={disabled}
        maxRows={4}
      />
    </InputVertical>
  );
}
