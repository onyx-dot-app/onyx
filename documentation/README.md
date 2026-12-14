# Onyx Docs

The source of [docs.onyx.app](https://docs.onyx.app), built with [Mintlify](https://mintlify.com/). Navigation,
redirects, and site settings live in `docs.json`.

## Preview locally

Needs Node >= 18, `bun`, and the backend Python environment (see the repo `CONTRIBUTING.md`).

```bash
npm i -g mint
cd documentation
scripts/generate.sh   # builds logos/icons from web/lib/opal and openapi.json from the backend
mint dev
```

## Publishing

Production follows the stable Onyx releases, not `main`. When a release is tagged as the latest stable version,
CI publishes the docs for every minor release since v5.0, each from that minor's newest stable tag.
The latest release is at the site root. Older releases are under `/vX.Y/` and readers pick them in the version picker.
Changes on `main` ship with the next release.

A docs fix for a release must land on its `release/vX.Y` branch. To publish it before the next tag,
run the Docs Publish workflow with "Docs hotfix" set. Then every version takes its docs from its release branch.

`scripts/combine_versions.py` builds the multi-version site. In each older copy,
it adds the `/vX.Y` prefix to root-relative links and assets that exist in that version.
It also points each API page at that version's OpenAPI spec. Write links to the root path, as usual.

See `AGENTS.md` for writing rules and checks.
