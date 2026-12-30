# Personal index: cloud session report

Written 2026-12-30 (UTC). No PR was opened, merged, approved or enqueued.

## Short status

- **Task 1 is done to the limit of the handoff.** Round 7, round 8 and round 9 are on the open
  PRs (branches 02 to 18). Round 9 was the second and last extra review round. All bot threads
  of rounds 7 and 8 have a reply and are resolved.
- **Greptile after round 9:** 5/5 on 13 PRs. 9 new bot threads are open on 6 PRs (list below).
  They have no reply: a fix for them is a round 10, which the handoff does not allow.
- **CI is green on all 18 PRs**, with one stale entry on #20192 (see the table).
- **Task 2 is pushed.** The Notion, ServiceNow, Drive content and e2e stacks are rebased on the
  final tip of branch 18 (`e2bae023f2`). No PR was opened for them.
- **Not done:** the `wip/pi-r7/*` and `wip/pi-r9/*` branches are still on the remote. The
  session could not delete a branch (the proxy refuses a git delete, and the permission system
  refused the REST delete).

## Task 1: the open PRs

| PR | Branch | Pushed SHA | Greptile | CI | Open bot threads |
| --- | --- | --- | --- | --- | --- |
| 20183 | 01-data-model | `9405116754` (no change) | 5/5 | pass | 0 |
| 20184 | 02-recheck-interface | `4a7dd7eba6` | 5/5 | pass | 1 |
| 20185 | 03-templates | `ab198ee5ff` | 5/5 | pass | 0 |
| 20186 | 04-connect | `50ce87bad5` | 5/5 | pass | 0 |
| 20187 | 05-predownload-gate | `2d5151cdcd` | 5/5 | pass | 0 |
| 20188 | 06-revocation | `3c448a5ab4` | 5/5 | pass | 0 |
| 20189 | 07-retrieval-check | `e74a355b07` | 4/5 | pass | 2 |
| 20190 | 08-hierarchy | `00eabf3e31` | 3/5 | pass | 3 |
| 20191 | 09-safety-net | `d3f97f9b5c` | 5/5 | pass | 0 |
| 20192 | 10-drive | `28bf6a65bb` | 4/5 | pass, with one stale `backend-check` failure | 1 |
| 20193 | 11-drive-e2e | `8ff2d2fd5c` | 4/5 | pass (full integration matrix) | 1 |
| 20195 | 12-content-role | `43e77017db` | 5/5 | pass | 0 |
| 20196 | 13-content-credential | `dce5b92460` | 5/5 | pass | 0 |
| 20197 | 14-listing-only | `26a6d6c5e3` | 5/5 | pass | 0 |
| 20198 | 15-first-listing-window | `0f541cc5b2` | 5/5 | pass | 0 |
| 20199 | 16-sync-revoke | `ae86473828` | 5/5 | pass | 0 |
| 20200 | 17-sync-conditional-grants | `0ab8ea5f59` | 4/5 | pass | 1 |
| 20201 | 18-sync-check-config | `e2bae023f2` | 5/5 | pass (full integration matrix) | 0 |

20203 was left alone.

Notes on the table:

- The Greptile scores are for the round-9 commits. After that review, one more push changed
  one line of one test in branch 03 (the CI fix below). No new review was requested for it.
- The pushes started many duplicate workflow runs, and GitHub cancelled some or did not start
  them. The session ran those again. On #20192 the real Python Checks run passed, but a
  `backend-check` entry from a cancelled duplicate run still shows as failed. A re-run from the
  PR page, or the next push, clears it.

### WIP decision that the handoff named: option (a)

Built as option (a). CONTENT pairs also gate.

### Round 8

- Fixed 11 of the 13 round-7 findings. Defect classes: feature map rows that named wrong or
  missing paths; EE tests with no `RUN_EE_TESTS` gate; a user pair's credential error that
  paused the pair in the connector runner; no depth limit on tabs; helpers written two times.
- Two #20190 findings (a moved file, a renamed folder under `claim_only`) were answered as by
  design and added to the "Known limitations" of the #20190 description.
- The three findings that were declined before stay declined: #20188 cleanup race, #20192 Drive
  download restriction, #20189 second pooled connection.

### Round 9

All 11 threads have a reply and are resolved.

| PR | Defect class | Fix |
| --- | --- | --- |
| 20184 | Logic written two times | `_refresh_with_lock` serves both refresh paths |
| 20185 | Missing off-switch | **Declined**: product decision, see Decisions |
| 20186 | EE test with no gate | `RUN_EE_TESTS` skip on two indexing tests |
| 20186 | Fields that nothing reads | Removed three `MemberPairRow` fields |
| 20188 | Type that is too wide | Type parameter on the two claim helpers |
| 20189 | Request waits on a slow source call | The rejected-token report runs in a thread and joins only until the deadline. New test, which fails without the fix |
| 20189 | Feature map row with missing paths | `PATHS.md` row lists the personal index database modules |
| 20192 | Test in a commit before its dependency | `test_ha_user_pair_tree.py` moved to branch 11 |
| 20193 | Loose test types | Typed the two Drive test helpers |
| 20196 | Missing authorization check | The content credential now passes the credential use rule. New test. Description updated |
| 20200 | Helper written two times | `target_token_source` has one definition |

### CI fix after round 9

`integration-tests (tests-pool-19)` failed on the two PRs that run the full matrix. Cause:
four tests in `test_tc_templates_api.py` sent `input_type: "load_state"`, which the mock
connector does not accept, so the create route answered 400, as it must. The tests now send
`"poll"`. The full matrix passes on #20193 and #20201. The other round-8 failures were
infrastructure: a cancelled job and a failed Go module download.

### Open bot threads after round 9 (no reply, not fixed)

| PR | Thread | Finding | First opinion |
| --- | --- | --- | --- |
| 20184 | 5094028301 | P2. Token-rejection helpers land before their first reader (#20186, #20189) | Valid by the stack rule. Costly to move; ask for an exception or move them |
| 20189 | 5094029169 | P2. Two feature map pages do not list the document exclusion filter | Valid, small |
| 20189 | 5094029176 | P2. A nonnumeric `PERSONAL_INDEX_RECHECK_BUDGET_S` breaks the import | Valid, small. The loader must log and return a default |
| 20190 | 5094023710 | P1. The folder picker stops after one visible file when the first page has no child folder | Looks valid. Needs a test before a fix |
| 20190 | 5094023713 | P1. The Postgres tool's `count=true` leaves out folders that need a re-check, but the listing shows them | Looks valid. Decide: count them, or change the text that says the count is exact |
| 20190 | 5094023720 | P2. `access-control.md` leaves out the Postgres tool re-check and one exclusion | Valid, small |
| 20192 | 5094018021 | P2. A test adds a second `_slim_ids` helper | Valid, small |
| 20193 | 5094021632 | P2. Notice checks use string literals, not `RecheckNoticeReason` | Valid, small |
| 20200 | 5094022566 | P2. `_sync_target` repeats `_content_target` | Valid, small |

Checks at the final tip: `ty` clean at commits 02, 04, 06, 07, 08, 10, 11, 13, 14, 16, 17 and
18; `prek` clean; external dependency tests for the personal index, Drive and hierarchy 396
passed (run before the one-line CI fix).

## Task 2: new stacks (plain branches, no PRs)

All are rebased on `e2bae023f2`, the tip of `feat/personal-index-stack/18-sync-check-config`
on the remote.

### Notion: `feat/personal-index-notion/01..09`

| Branch | SHA |
| --- | --- |
| 01-mock-notion-server | `dad05b2bc3` |
| 02-notion-user-token | `5326beef26` |
| 03-notion-listing | `d9c734d231` |
| 04-notion-source-budget | `8c293c9370` |
| 05-notion-recheck | `a8c712d1d0` |
| 06-index-only-integration | `9846251ea0` |
| 07-notion-integration | `4f39317c48` |
| 08-notion-e2e | `bf93219c0a` |
| 09-notion-docs | `3c83926cef` |

Built:

- Migration `a1546e7aeaa5` now has `down_revision = "76405c729a67"`. One head. Upgrade ran on a
  local database.
- N3, as a new commit on branch 05: `set_personal_index_role`; in template mode the connector
  reads reader-neutral content (no inline database row text, no synced copies, no mentions in
  titles, table cells and property text, and an allowlist of property types with no rollup,
  relation or formula); `same_content_for_every_reader = True`; `requires_content_credential`.
- G5: `personal_index_workspace()` from the bot's workspace id. G6: `second_listing_after_s`
  is 1 hour.

Tests: Notion unit tests 190 passed. `test_notion_user_listing_tree.py` ran and passed, so its
xfail mark is removed. The three xfail marks in
`tests/integration/tests/personal_index/test_notion_pending.py` are still there: integration
tests cannot run in the session. N8 tests are written and not run.

**Release gate, not removed:** live checks L2, P1 and P2. N9 (docs) must not merge before it.

### ServiceNow: `feat/personal-index-servicenow`

| Branch | SHA |
| --- | --- |
| 03-recheck (rebased) | `b64e6fe0e2` |
| 04-template-mode (new, SN4) | `43f695d52d` |

SN1 and SN2 have no change. SN4 is a new branch so that 03 is only a rebase.

Built in SN4: `requires_content_credential`, `supports_listing_only`,
`set_personal_index_role`; a user listing with the user's token (knowledge base nodes, category
nodes and article ids, one knowledge base for each call, no article body); a content pair check
that refuses an instance with knowledge blocks or with an added read ACL on an article field,
and a credential that reads no ACL row.

Tests: ServiceNow unit tests 51 passed (8 new, on the mock instance). `ty` and `prek` clean.
Nothing ran against a real instance.

### Drive content pair: `feat/personal-index-drive-content`

| Branch | SHA |
| --- | --- |
| 01-listing-only (rebased) | `be51a37e47` |
| 02-content-role (new, DC2) | `372ff8c535` |

Built in DC2: the CONTENT pair reads Docs without suggestions through
`set_personal_index_role`; `personal_index_workspace()` returns the Workspace domain. The
feature map and the commit message have the line that a file which a PUBLIC standard connector
also indexes stays public, and that this is not a leak. There is no customer docs page for the
Drive personal index, so no docs page has the line.

Tests: Drive unit tests 492 passed. External dependency tests for Drive, the content
credential and listing-only 125 passed.

### e2e: `feat/personal-index-e2e/01..13`

| Branch | SHA |
| --- | --- |
| 01-mock-drive-oauth | `80eff10aa7` |
| 02-mock-drive-controls | `96792674ae` |
| 03-worker-env-hook | `ad2f234403` |
| 04-e2e-harness | `6105d91a06` |
| 05-onboarding | `ecff65bba1` |
| 06-search | `030a604bb1` |
| 07-lifecycle | `22731e80cd` |
| 08-content-pair | `8fe7b331f5` |
| 09-catalog-setup | `458efe7c49` |
| 10-sync-check (WIP) | `9086421091` |
| 11-safety-net (WIP) | `a0edfd0ae3` |
| 12-community-downgrade (WIP) | `a2f283ac24` |
| 13-ci (new) | `2640341c9c` |

Done:

- S19: admin search shows none of the user-pair-only documents (comment and assertion).
- Re-grant: the file shows at once after the index run; the test no longer clears the cache.
- CI, on new branch 13: `personal_index_e2e` runs as its own job in
  `pr-integration-tests.yml`. PR and main runs use `-m "not nightly"`. The scheduled run uses
  `-m nightly`. The marker goes to pytest through `PYTEST_ADDOPTS`.
- `ty` clean. 45 tests collect; 2 of them are nightly.

**Not run** (the session has no embedding model and no EE license, so no full Onyx stack):
every module. `test_e2e_onboarding`, `test_e2e_search`, `test_e2e_lifecycle`,
`test_e2e_content_pair`, `test_e2e_catalog_setup`, `test_e2e_sync_check` (WIP),
`test_e2e_safety_net` (WIP, nightly part), `test_e2e_community_downgrade` (WIP, nightly).
The workflow change did not run either, and the workflow linter (`zizmor`) could not reach
GitHub from the session.

## Tests that did not run, in one list

- All integration tests and all e2e modules.
- The Notion pending tests and the N8 tests.
- Live checks: Notion L2, P1, P2; ServiceNow PDI tests.
- Unit suites that need a blocked network host fail in the session for that reason (chat
  prepare, sandbox proxy, outbound targets, chunker, search prompt budget).

## Decisions for you

1. **The 9 open bot threads.** Recommendation: do one more round. Seven are small. The two P1
   on #20190 (folder picker, Postgres tool count) need a test each before a fix.
2. **Stored connector files and the re-check.** A background security review of the push
   flagged `_user_can_access_connector_file` in `backend/onyx/access/access.py`. The stack
   does not change it. It serves a stored file by the index ACL and does not run the personal
   index re-check. If a personal index document has a stored file, a user who lost access at
   the source can read that file by its id until the revoke task deletes the row.
   Recommendation: check if a user pair document can have `Document.file_id`; if yes, run
   `recheck_document_ids` in that function before the first release.
3. **#20185 off-switch.** Greptile asks for a way to turn the personal index off when no
   feature flag provider is configured. Declined for now. Recommendation: add an environment
   variable only if a self-hosted admin needs it; it is a new public setting with docs.
4. **A user pair's credential error no longer pauses the pair** (round 8). Recommendation:
   keep. The user signs in again and the pair continues.
5. **#20190 known limitation**: a moved file or a renamed folder keeps its first parent under
   `claim_only`. Recommendation: accept for the first release.
6. **#20185 downgrade lock window and #20201 in-flight cache window**, as described on those
   PRs. Recommendation: accept; both are short and fail closed.
7. **Notion N3** was built from the handoff line, with no detailed plan. "No inline database
   rows" was read as: a page does not include the text of the rows of a database inside it.
   It sits on branch 05. Recommendation: check the reading and the branch before review.
8. **ServiceNow SN4 content check** has three known limits (also in the commit message):
   it tells a shipped ACL from an added one by `sys_created_by`, which only the mock confirms
   and which misses a shipped ACL that an admin changed; it does not read wildcard ACL names or
   tables that extend `kb_knowledge`; it runs at content pair validation, not at search time.
   Recommendation: keep ServiceNow behind its release gate, verify the rule on a PDI, and
   decide if the per-user re-check must also request the article fields.
9. **Drive workspace check** refuses a user from another domain. Recommendation: keep.
10. **e2e CI job** (`feat/personal-index-e2e/13-ci`) has not run. Recommendation: run the
    e2e modules on a full stack first, then let the workflow change run on a draft PR.
11. **Branch cleanup**: delete `wip/pi-r7/*` and `wip/pi-r9/*`. The session could not.
