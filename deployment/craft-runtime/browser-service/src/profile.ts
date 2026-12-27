import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

/** The file that a takeover writes in the profile (BrowserService `signInMarker`). */
export const SIGN_IN_MARKER = "onyx-signed-in";
/**
 * The file that this service writes after it closes Chrome cleanly: a hash of the profile files that each
 * Chrome run changes. A service that does not write the marker (an older release) changes them too.
 */
export const PROFILE_STAMP = "onyx-profile-version";

// Chrome writes Local State and Preferences at each run, and the cookies at each sign-in.
const FINGERPRINT_FILES = ["Local State", "Default/Preferences", "Default/Cookies", "Default/Network/Cookies"];

const fingerprint = async (profile: string) => {
  const hash = NodeCrypto.createHash("sha256");
  for (const name of FINGERPRINT_FILES) {
    const content = await NodeFSP.readFile(NodePath.join(profile, name)).catch(() => null);
    hash.update(`${name}\0${content === null ? "absent" : content.length}\0`);
    if (content !== null) hash.update(content);
  }
  return `2:${hash.digest("hex")}`;
};

/**
 * Runs before Chrome starts on `profile`. A profile with browser data can hold sign-ins unless this
 * service closed Chrome last and the files did not change after that. Else another service used it, for
 * example a release before the marker or a rollback to one, or this service stopped before it closed
 * Chrome: it gets the marker. The stamp goes, so a stop that does not close Chrome leaves none.
 */
export const prepareProfile = async (profile: string) => {
  const stampPath = NodePath.join(profile, PROFILE_STAMP);
  const stamp = await NodeFSP.readFile(stampPath, "utf8").catch(() => null);
  await NodeFSP.mkdir(profile, { recursive: true });
  const data = (await NodeFSP.readdir(profile)).filter((name) => name !== PROFILE_STAMP && name !== SIGN_IN_MARKER);
  if (data.length > 0 && stamp?.trim() !== (await fingerprint(profile)))
    await NodeFSP.writeFile(NodePath.join(profile, SIGN_IN_MARKER), "");
  await NodeFSP.rm(stampPath, { force: true });
};

/** Runs after Chrome closed cleanly, before the profile is saved. */
export const stampProfile = async (profile: string) => {
  await NodeFSP.writeFile(NodePath.join(profile, PROFILE_STAMP), `${await fingerprint(profile)}\n`);
};
