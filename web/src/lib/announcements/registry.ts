import type { Route } from "next";

interface AnnouncementSlide {
  title: "agentsInCustomize.moved.title" | "agentsInCustomize.mention.title";
  description:
    | "agentsInCustomize.moved.description"
    | "agentsInCustomize.mention.description";
  /** The base name of `-light.webp` and `-dark.webp` in
   * `public/announcements/`, 1280×640. */
  image: string;
}

export interface Announcement {
  /** A key of `PRODUCT_ANNOUNCEMENTS` in the backend, which decides who sees
   * the announcement. */
  id: string;
  slides: [AnnouncementSlide, ...AnnouncementSlide[]];
  /** The page of the feature, offered on the last slide. */
  link: { label: "agentsInCustomize.link"; href: Route };
}

/** The "what's new" modals, the most important first. */
export const ANNOUNCEMENTS: Announcement[] = [
  {
    id: "agents_in_customize_v1",
    slides: [
      {
        title: "agentsInCustomize.moved.title",
        description: "agentsInCustomize.moved.description",
        image: "agents-in-customize",
      },
      {
        title: "agentsInCustomize.mention.title",
        description: "agentsInCustomize.mention.description",
        image: "agents-mention",
      },
    ],
    link: { label: "agentsInCustomize.link", href: "/app/customize/agents" },
  },
];
