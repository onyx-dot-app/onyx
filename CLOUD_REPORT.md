# Personal index: cloud session report

Written 2026-12-30 (UTC). No PR was opened, merged, approved or enqueued.

## Short status

- **Round 8 is on the open PRs** (stack 1 and stack 2, branches 02 to 18). All 13 round-7 bot
  threads have a reply and are resolved.
- **Round 9 (the last allowed round) is NOT on the PR branches.** The session's permission
  system refused the force-with-lease push of the 17 PR branches. The round-9 commits are on
  `wip/pi-r9/feat/personal-index-stack/02..18`. See "To finish round 9".
- **Task 2 is pushed.** The Notion, ServiceNow, Drive content and e2e stacks are rebased on the
  round-9 tip (`wip/pi-r9/feat/personal-index-stack/18-sync-check-config`, `d84bfe5407`), not on
  the round-8 tip that the PR branch has now.
- `wip/pi-r7/*` branches are still on the remote. The session could not delete a branch (the
  proxy refuses a git delete, and the permission system refused the REST delete).

## Task 1: the open PRs

State after round 8, polled after all CI runs ended. "Round 9 local" is the commit that waits
on `wip/pi-r9/...`.

| PR | Branch | Pushed SHA (round 8) | Greptile | CI | Open bot threads | Round 9 local |
| --- | --- | --- | --- | --- | --- | --- |
| 20183 | 01-data-model | `9405116754` (no change) | 5/5 | pass | 0 | no change |
| 20184 | 02-recheck-interface | `2f3ccf49e4` | 4/5 | pass | 1 | `4a7dd7eba6` |
| 20185 | 03-templates | `bfd0e77513` | 4/5 | pass | 1 (declined) | `6be366b746` |
| 20186 | 04-connect | `efba4f875c` | 4/5 | pass | 2 | `17b0f2d06c` |
| 20187 | 05-predownload-gate | `152c3ab0fb` | 5/5 | pass | 0 | `16359b4b6d` |
| 20188 | 06-revocation | `6682b96207` | 4/5 | `playwright-required` failed | 1 | `0d08084cd9` |
| 20189 | 07-retrieval-check | `851dbca276` | 4/5 | pass | 2 | `c70c7b4d9f` |
| 20190 | 08-hierarchy | `e2c0554823` | 5/5 | pass | 0 | `6cd7b18702` |
| 20191 | 09-safety-net | `f1cf97d4a1` | 5/5 | pass | 0 | `9cd6877a1b` |
| 20192 | 10-drive | `df651a57c5` | 4/5 | pass | 1 | `9ddcd813f7` |
| 20193 | 11-drive-e2e | `dc5efad270` | 4/5 | `integration-tests (tests-pool-19)` failed | 1 | `a6c05cf3ca` |
| 20195 | 12-content-role | `8ef6857b09` | 5/5 | pass | 0 | `1b10e8f329` |
| 20196 | 13-content-credential | `24d8a85e76` | 4/5 | pass | 1 | `240e83214a` |
| 20197 | 14-listing-only | `ad7b48c512` | 5/5 | pass | 0 | `5ce332c13b` |
| 20198 | 15-first-listing-window | `20c90efb64` | 5/5 | pass | 0 | `6fa2bdbc68` |
| 20199 | 16-sync-revoke | `67a1adf82d` | 5/5 | pass | 0 | `1f39358b5d` |
| 20200 | 17-sync-conditional-grants | `601f944dd9` | 4/5 | `golang (./terraform-provider-onyx)` failed | 1 | `513fe74dd9` |
| 20201 | 18-sync-check-config | `0344b61eec` | 5/5 | `integration-tests (tests-pool-19)` failed | 0 | `d84bfe5407` |

20203 was left alone.

The CI failures were not examined. `tests-pool-19` fails on 20193 and 20201 (the two stack
tips that run the full pool), so a test of the stack can be the cause. The Playwright and
Terraform provider jobs do not look related to these diffs, but that is a guess.

### WIP decision that the handoff named: option (a)

Built as option (a). CONTENT pairs also gate.

### Round 8 (pushed)

- Fixed 11 of the 13 round-7 findings. Defect classes: feature map rows that named wrong or
  missing paths; EE tests with no `RUN_EE_TESTS` gate; a user pair's credential error that
  paused the pair in the connector runner; no depth limit on tabs; helpers written two times.
- Two #20190 findings (a moved file, a renamed folder under `claim_only`) were answered as by
  design and added to the "Known limitations" of the #20190 description.
- The three findings that were declined before stay declined: #20188 cleanup race, #20192 Drive
  download restriction, #20189 second pooled connection.

### Round 9 (on `wip/pi-r9/*`, not on the PRs)

| PR | Thread | Defect class | Fix |
| --- | --- | --- | --- |
| 20184 | 5093637000 | Logic written two times | `_refresh_with_lock` serves both refresh paths |
| 20185 | 5093630090 | Missing off-switch | **Declined**: product decision, see Decisions |
| 20186 | 5093632653 | Fields that nothing reads | Removed three `MemberPairRow` fields |
| 20186 | 5093632659 | EE test with no gate | `RUN_EE_TESTS` skip on two tests |
| 20188 | 5093622143 | Type that is too wide | Type parameter on the two claim helpers |
| 20189 | 5093624654, 5093624660 | Request waits on a slow source call | The rejected-token report runs in a thread and joins only until the deadline. New test, which fails without the fix |
| 20192 | 5093622059 | Test in the wrong commit | `test_ha_user_pair_tree.py` moved to 11 |
| 20193 | 5093621607 | Loose test types | Typed the two Drive test helpers |
| 20196 | 5093627129 | Missing authorization check | The content credential now passes the credential use rule. New test |
| 20200 | 5093623393 | Helper written two times | `target_token_source` has one definition |

Checks at the round-9 tip: `ty` clean, `prek` clean, external dependency tests for the personal
index, Drive and hierarchy 396 passed. `ty` was run at commits 02, 04, 06, 07, 08, 16, 17, 18.
It was not run again at 10, 11 and 13 after the last amend.

### To finish round 9

1. Fetch. Check that each PR branch is at its "Pushed SHA (round 8)" in the table.
2. For each branch 02 to 18, push `wip/pi-r9/feat/personal-index-stack/NN-...` to
   `feat/personal-index-stack/NN-...` in one `git push --atomic` with one
   `--force-with-lease=<branch>:<round 8 SHA>` for each branch.
3. Reply to and resolve the 11 open threads (the table gives the content), then comment
   `@greptile review` on each PR.
4. The #20189 description has its round-9 line. The #20196 description does not: add one line
   that the content credential must pass the credential use rule.
5. Delete `wip/pi-r7/*` and `wip/pi-r9/*`.

## Task 2: new stacks (plain branches, no PRs)

All are rebased on `d84bfe5407`. When round 9 lands on the PR branches with the same commits,
no more rebase is necessary.

### Notion: `feat/personal-index-notion/01..09`

| Branch | SHA |
| --- | --- |
| 01-mock-notion-server | `bcc304e771` |
| 02-notion-user-token | `faf5ace4fc` |
| 03-notion-listing | `8032bd7626` |
| 04-notion-source-budget | `3275b983b6` |
| 05-notion-recheck | `f7c5d2e74a` |
| 06-index-only-integration | `4e078163b2` |
| 07-notion-integration | `f8c49720ff` |
| 08-notion-e2e | `c8f8ba2770` |
| 09-notion-docs | `645ea541b3` |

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
| 03-recheck (rebased) | `036bd35752` |
| 04-template-mode (new, SN4) | `9c628acaab` |

SN1 and SN2 have no change. SN4 is a new branch so that 03 is only a rebase.

Built in SN4: `requires_content_credential`, `supports_listing_only`,
`set_personal_index_role`; a user listing with the user's token (knowledge base nodes, category
nodes and article ids, one knowledge base for each call, no article body); a content pair check
that refuses an instance with knowledge blocks or with an added read ACL on an article field,
and a credential that cannot read the ACL table.

Tests: ServiceNow unit tests 51 passed (8 new, on the mock instance). `ty` and `prek` clean.
Nothing ran against a real instance.

### Drive content pair: `feat/personal-index-drive-content`

| Branch | SHA |
| --- | --- |
| 01-listing-only (rebased) | `501e850815` |
| 02-content-role (new, DC2) | `8b47192485` |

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
| 01-mock-drive-oauth | `9d7f5c440f` |
| 02-mock-drive-controls | `822f80d143` |
| 03-worker-env-hook | `f74f9b41e8` |
| 04-e2e-harness | `a8fcd8c3ee` |
| 05-onboarding | `be11ab72fb` |
| 06-search | `b3fca35067` |
| 07-lifecycle | `f08be25c44` |
| 08-content-pair | `b6686124c9` |
| 09-catalog-setup | `2bbec40966` |
| 10-sync-check (WIP) | `b439d6d052` |
| 11-safety-net (WIP) | `3481c6b1b0` |
| 12-community-downgrade (WIP) | `48c1dfa677` |
| 13-ci (new) | `f9f1c17f62` |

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

1. **Round-9 push.** Recommendation: push it (steps above). The commits are small and each
   answers one bot thread.
2. **#20185 off-switch.** Greptile asks for a way to turn the personal index off when no
   feature flag provider is configured. Declined for now. Recommendation: add an environment
   variable only if a self-hosted customer needs it; it is a new public setting with docs.
3. **A user pair's credential error no longer pauses the pair** (round 8). Recommendation:
   keep. The user signs in again and the pair continues.
4. **#20190 known limitation**: a moved file or a renamed folder keeps its first parent under
   `claim_only`. Recommendation: accept for the first release.
5. **#20185 downgrade lock window and #20201 in-flight cache window**, as described on those
   PRs. Recommendation: accept; both are short and fail closed.
6. **CI failures** on 20188, 20193, 20200, 20201 need a look. Start with `tests-pool-19`.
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
10. **Branch cleanup**: delete `wip/pi-r7/*` now, and `wip/pi-r9/*` after round 9 is pushed.
