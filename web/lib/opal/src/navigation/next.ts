// Next's own route reads and server helpers, unchanged. They live here so that
// nothing outside @opal/navigation imports `next/navigation`. The URL reads
// (`usePathname`, `useSearchParams`) are in `hooks.ts`: they follow a click
// at once.
export {
  useParams,
  useSelectedLayoutSegment,
  useSelectedLayoutSegments,
  redirect,
  permanentRedirect,
  notFound,
  RedirectType,
  type ReadonlyURLSearchParams,
} from "next/navigation";
