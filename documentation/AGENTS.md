# Onyx docs

`documentation/` is the customer documentation (Mintlify, https://docs.onyx.app).

- Before you write or edit a page, read `.agents/skills/docs-writing/SKILL.md` and follow it.
- Write for customers who self-host or use Onyx Cloud. Do not document multi-tenant operations
  (tenant provisioning, the control plane, `MULTI_TENANT`-only code).
- Behavior a reader can see (freshness, deletion, permissions, limits, failure handling) is not
  internal. Do not rename editions or plans.
- `scripts/generate.sh` builds logos, icons and the OpenAPI reference. To add a logo or icon, add
  it to Opal and map it in `scripts/generated_assets.json`.
- Production docs show each minor release since v5.0, with the latest stable release at the site
  root. A fix for a release also lands on its `release/vX.Y` branch.
