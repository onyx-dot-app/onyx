// Plugins require UUID syntax. Reserve a zero-version range for their examples.
export function isFixtureId(id: string | number | undefined | null) {
  return (
    process.env.NODE_ENV !== "production" &&
    id != null &&
    /^(?:dev-(?:chat|task|run|file|version)-\d+|00000000-0000-0000-0000-00001986[01]\d{3}|9860000\d{3})$/.test(
      String(id)
    )
  );
}
