import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

/** The file that a takeover writes in the profile (BrowserService `signInMarker`). */
export const SIGN_IN_MARKER = "onyx-signed-in";
/** The file that tells that this version of the service made the profile or already checked it. */
export const PROFILE_STAMP = "onyx-profile-version";

/**
 * Runs before Chrome starts on `profile`. A profile with browser data but no stamp was saved before the
 * service wrote the sign-in marker, so it can hold sign-ins: it gets the marker. A new profile gets only
 * the stamp, before any page opens in it.
 */
export const prepareProfile = async (profile: string) => {
  const stamp = NodePath.join(profile, PROFILE_STAMP);
  if (NodeFS.existsSync(stamp)) return;
  await NodeFSP.mkdir(profile, { recursive: true });
  if ((await NodeFSP.readdir(profile)).length > 0) await NodeFSP.writeFile(NodePath.join(profile, SIGN_IN_MARKER), "");
  await NodeFSP.writeFile(stamp, "1\n");
};
