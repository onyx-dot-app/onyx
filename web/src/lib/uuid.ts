/** The source of a UUID pattern, for a regex that holds one. */
export const UUID_SOURCE =
  "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";

const UUID = new RegExp(`^${UUID_SOURCE}$`, "i");

export function isUuid(value: string): boolean {
  return UUID.test(value);
}
