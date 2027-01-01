"use client";

import { useState } from "react";
import Image from "next/image";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { Button, Modal, Pagination } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { useAnnouncement } from "@/lib/announcements/hooks";
import type { Announcement } from "@/lib/announcements/registry";
import { useAppPosition } from "@/lib/navigation/hooks";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";
import { useUser } from "@/providers/UserProvider";

interface AnnouncementContentProps {
  announcement: Announcement;
  onClose: () => void;
}

function AnnouncementContent({
  announcement: { slides, link },
  onClose,
}: AnnouncementContentProps) {
  const t = useTranslations("announcements");
  const { resolvedTheme } = useTheme();
  const [page, setPage] = useState(1);
  const slide = slides[page - 1] ?? slides[0];
  const isLast = page === slides.length;

  return (
    <Modal.Content width="md" height="lg">
      {/* Each image is mounted, so the next slide shows with no flash. */}
      {slides.map(({ image }) => (
        <Image
          key={image}
          src={`/announcements/${image}-${resolvedTheme === "dark" ? "dark" : "light"}.webp`}
          alt=""
          width={1280}
          height={640}
          loading="eager"
          unoptimized
          className={cn(
            // On a low screen the buttons stay in view.
            "h-auto w-full object-cover object-top [@media(max-height:40rem)]:max-h-[35dvh]",
            image !== slide.image && "hidden"
          )}
        />
      ))}
      <Modal.Header
        title={t(slide.title)}
        description={t(slide.description)}
        onClose={onClose}
      />
      <Modal.Footer justifyContent="between">
        {slides.length > 1 && (
          <Pagination
            variant="simple"
            currentPage={page}
            totalPages={slides.length}
            onChange={setPage}
          />
        )}
        <Section flexDirection="row" justifyContent="end" gap={2}>
          {isLast ? (
            <>
              <Button prominence="secondary" href={link.href} onClick={onClose}>
                {t(link.label)}
              </Button>
              <Button onClick={onClose}>{t("done")}</Button>
            </>
          ) : (
            <>
              <Button prominence="secondary" onClick={onClose}>
                {t("notNow")}
              </Button>
              <Button onClick={() => setPage(page + 1)}>{t("next")}</Button>
            </>
          )}
        </Section>
      </Modal.Footer>
    </Modal.Content>
  );
}

/** Shows a "what's new" modal one time to each user it is for. It opens only
 * over the start page, so it does not interrupt a chat. */
export default function AnnouncementModal() {
  const { user } = useUser();
  const appPosition = useAppPosition();
  const readOnly = usePlaygroundReadOnly();
  const { announcement, dismiss } = useAnnouncement(
    !!user && !user.is_anonymous_user && !readOnly && appPosition.isNewSession()
  );

  return (
    <Modal open={!!announcement} onOpenChange={(open) => !open && dismiss()}>
      {announcement && (
        <AnnouncementContent announcement={announcement} onClose={dismiss} />
      )}
    </Modal>
  );
}
