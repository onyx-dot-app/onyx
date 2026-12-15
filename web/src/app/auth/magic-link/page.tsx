import MagicLinkRedeem from "@/app/auth/magic-link/MagicLinkRedeem";
import { getAuthTypeMetadataSS } from "@/lib/auth/svcSS";

/** Opened from the sign-in email. The token is redeemed here, by a POST, so a
 * mail scanner that fetches the link cannot use it up. */
export default async function Page() {
  // A failed read counts as not the playground.
  const authTypeMetadata = await getAuthTypeMetadataSS().catch(() => null);
  return (
    <MagicLinkRedeem isPlayground={authTypeMetadata?.isPlayground ?? false} />
  );
}
