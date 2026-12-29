# Mock ServiceNow server

A local stand-in for one ServiceNow instance. Use it to test the ServiceNow Knowledge connector
without an instance: per-user access, user-criteria changes, errors, short pages, and the OAuth
sign-in.

## What it serves

| API | Routes |
| --- | --- |
| Table API | `GET /api/now/table/{table}` and `GET /api/now/table/{table}/{sys_id}` for `kb_knowledge`, `kb_knowledge_base`, `kb_category`, `kb_knowledge_block`, `user_criteria`, `kb_uc_can_read_mtom`, `kb_uc_cannot_read_mtom`, `sys_security_acl`, `sys_user` |
| OAuth | `GET` and `POST /oauth_auth.do` (a login form), `POST /oauth_token.do` (`authorization_code` with PKCE, `refresh_token`, `client_credentials`, `password`), `POST /oauth_revoke_token.do` |
| Control | `/_mock/*` (below), `GET /health` |

Table API parameters: `sysparm_query`, `sysparm_fields`, `sysparm_limit`, `sysparm_offset`,
`sysparm_no_count`, `sysparm_exclude_reference_link`, and `sysparm_display_value=false`. Each
answer has a `Link` header with `rel="next"` while rows remain, and `X-Total-Count`.

`sysparm_query` supports `=`, `!=`, `IN`, `NOT IN`, `>`, `>=`, `<`, `<=`, `STARTSWITH`,
`ISEMPTY`, `ISNOTEMPTY`, `^` (AND), `ORDERBY` and `ORDERBYDESC`. A term it does not know, or an
unknown field, returns `400`. A real instance can return every row instead
(`glide.invalid_query.returns_no_rows`).

## Access rules

It copies the instance behavior that the connector depends on:

- **Rows.** An `admin` reads every row. Another user reads a knowledge base when no
  `cannot_read` criteria matches and a `can_read` criteria matches (or the base has none). An
  article also needs its own article-level criteria. `user_criteria`, `kb_uc_*` and
  `sys_security_acl` are for admins only; other users get `403`.
- **Pages.** The query cuts the page first, and the access filter runs on the page. So a page can
  hold fewer rows than `sysparm_limit`, or none, while a `next` link follows. `X-Total-Count`
  counts the rows before the filter.
- **Fields.** A field ACL (`field_acls`) that the user fails returns the field as `""`.
- **Denied and missing rows look the same.** A single-row read answers `404` "No Record found".
- **User-criteria changes do not touch the article.** A change to criteria, users or knowledge
  bases leaves `sys_updated_on` as it was.

It does not copy: script ACLs (a criteria's `script_result` map stands in for an advanced
script), domain separation, query ACLs, before-query business rules, session caching of user
criteria, the Knowledge Management API, or real latency.

## Control routes

The `/_mock` routes have no authentication. Publish the port on the loopback address, or on a
network that only the test processes reach.

| Route | Use |
| --- | --- |
| `POST /_mock/reset` | Delete every record, client, token, fault and counter |
| `POST /_mock/seed` | Add users, criteria, knowledge bases, categories, articles, blocks, field ACLs, OAuth clients and instance settings (`models.Seed`) |
| `POST /_mock/generate` | Replace everything with a corpus made from a seed (`models.GenerateRequest`); returns it |
| `PATCH /_mock/articles/{sys_id}`, `DELETE /_mock/articles/{sys_id}` | Edit (moves `sys_updated_on`, except for a change to criteria only), retire, delete |
| `PATCH /_mock/users/{user_name}`, `PATCH /_mock/criteria/{sys_id}`, `PATCH /_mock/knowledge-bases/{sys_id}`, `PATCH /_mock/settings` | Change access at runtime |
| `POST /_mock/tokens`, `POST /_mock/tokens/{token}/expire` | A bearer token for a user with no sign-in; make it expire |
| `GET /_mock/refresh-tokens?user_name=`, `POST /_mock/refresh-tokens/{token}/revoke` | Find and revoke a user's refresh token, for Reconnect tests |
| `POST /_mock/oauth/clients` | Register an OAuth client (`models.OAuthClient`) |
| `POST /_mock/oauth/next-user` | The next sign-in picks this user with no login form; `null` shows the form again |
| `POST /_mock/faults`, `DELETE /_mock/faults` | Answer matching requests with a status, headers and body, after a delay, `count` times (`models.FaultRule`) |
| `POST /_mock/paging` | Cap the rows a page takes, or return empty pages at given offsets |
| `GET /_mock/stats?user_name=&token=`, `POST /_mock/stats/reset` | Requests per route, user, table and token; rows returned per user; fields asked per user and table; each `sys_idIN` batch size; token requests per grant type; fault hits |

## TLS

ServiceNow instances are https only, and Onyx sends OAuth tokens only to https token endpoints. The
mock always serves https. At start it writes a new CA and a server certificate for the host names
it is reached at, in its TLS directory:

- `ca.pem`: the mock's CA.
- `ca-bundle.pem`: the public roots plus the mock's CA. Set `REQUESTS_CA_BUNDLE` and
  `SSL_CERT_FILE` of each Onyx process that calls the mock (API server and workers) to this file.
  Other https calls keep working, because the bundle holds the public roots.

## Run it

From this directory, with the backend virtualenv:

```bash
python -m mock_servicenow --port 9660 --tls-dir /tmp/mock-servicenow-tls \
  --host-name localhost --host-name 127.0.0.1
```

Or build the image. Mount the TLS directory, so the host can read the CA bundle:

```bash
docker build -t mock-servicenow backend/tests/integration/mock_services/mock_servicenow_server
docker run -p 127.0.0.1:9660:9660 -v /tmp/mock-servicenow-tls:/tls \
  -e MOCK_SN_HOST_NAMES=localhost,127.0.0.1,host.docker.internal mock-servicenow
```

Tests on the host start it with `mock_servicenow.launcher.start_mock_servicenow`, which binds a
free port first.

The connector refuses private and loopback hosts at the default SSRF Protection level. A test that
points a connector at the mock sets a lower level through the security settings.
