# Private demo mode

This change is prepared in an isolated Git worktree. It has not been deployed, enabled or tested against real Instagram traffic. No production checkout, database or worker was changed by this task.

## Behavior

1. Demo mode starts off. An authenticated workspace user opens Settings, Private demo and enters the personal Instagram username privately in the app. There is no preset username or identity override in application code.
2. The selected post must belong to that workspace and have no existing normal rule or campaign activity. Old webhook comments skipped before any rule existed do not exclude a post, provided they have no delivery attempts, message, public reply or followup work. Those receipts remain unchanged and are never replayed. Existing campaign posts, including inactive campaigns, cannot be repurposed. Demo posts remain reserved after disabling to prevent old jobs from becoming ordinary campaign sends.
3. Saving creates an inactive dedicated rule and a new configuration revision. It cancels only pending demo work. The user must create a fresh verification comment while demo mode is off. That verification comment never produces a reply.
4. Only a webhook accepted after signature verification may create a demo receipt. Its commenter ID and username are bound to the workspace account, Meta app ID and selected post. Display names, keywords, synthetic application events and missing IDs cannot verify identity.
5. The worker fetches the original comment through the existing authenticated Meta client. The response must contain matching `id`, `from.id`, `from.username`, `media.id`, text and an original timestamp after configuration or activation and no later than receipt. No notification timestamp fallback is allowed. Missing fields, conflicting identity, ads and replies to other comments fail closed.
6. Once identity is verified, the user can explicitly enable the demo. Only a later qualifying comment from that same scoped ID and username on that post can enter the send queue. The keyword is a content filter, not proof of identity.
7. Identity is fetched and checked again before the private DM and optional public acknowledgement, including retries. Configuration revisions are checked again after lookups. Disabling, editing or detecting an ambiguous identity invalidates pending demo work. The same operation lock serializes these changes with sends.
8. Accepted and uncertain send history is preserved. Late retry results cannot revive cancelled work or rewrite an uncertain result as unsent. An external send already submitted to Instagram cannot be recalled; disabling waits for the current serialized operation before acknowledging the change.

Meta documents the commenter ID and username in its [Instagram webhook reference](https://developers.facebook.com/docs/graph-api/webhooks/reference/instagram). This implementation additionally requires the Graph comment lookup to corroborate that identity. No live capability check was performed. If the installed permissions or API version do not return that evidence, demo sends remain blocked.

## Supported scope and limits

This version supports one initial private comment reply per person and post, plus an optional public acknowledgement. Existing duplicate protection remains in force across disable and enable cycles. Use another unused post for another completed demonstration.

An eligible demo reply joins the live group with new ordinary comments, shares and follow checks. Follow checks and verified demos retain priority within that group. After up to three live claims, an eligible older job gets a turn, so the ordinary backlog also progresses. Existing job contents remain unchanged. Provider pauses, adaptive message pacing and hourly sending limits still apply; demo activation never bypasses them.

Demo shares, follow gates, reminders, older invitations, bulk recovery and reconciliation are blocked. Their identity chains are not enabled by this implementation. Corresponding ordinary campaign flows remain available and are covered by the regression tests. Normal rules and queued messages are not converted, paused or edited by demo configuration.

This follows the existing single process, one worker per workspace architecture. Do not run multiple production worker replicas against the same workspace. A successful API response means Instagram accepted a message, not that the recipient read it.

## Implementation

1. `replylane/demo_mode.py` owns configuration, signature trusted receipt admission, scoped identity binding, revision cancellation and send authorization.
2. Schema version 16 adds `rules.demo_rule`, `events.demo_revision`, `demo_config` and `demo_receipts`. Existing rows receive ordinary campaign defaults. The migration is additive. Disconnect clears the new private records too.
3. The authenticated and CSRF protected endpoints are `GET /api/demo`, `PUT /api/demo` and `POST /api/demo/enabled`. The latter requires the current revision. No API accepts a user supplied verified identity or scoped ID override.
4. Engine, public reply, retry, earlier comment, share, follow and invitation paths consult or exclude demo policy. Both direct and beta gateway webhook routes pass trusted signature and app scope information through code arguments, never payload fields.
5. The Settings dialog uses the existing authenticated request helper. It clears previous identity fields before loading, does not enable automatically, and requires saving and reverifying changed settings.

## Validation

All test accounts, handles, IDs and tokens are synthetic. Python checks run under macOS `sandbox-exec` with network access denied. Every Instagram read and send is mocked. JavaScript control tests use a stub DOM and request function rather than a live browser. Visual browser inspection and real Meta compatibility remain pending.

The combined regression run passed 505 tests. After the final connection scope recheck was added, all 54 demo tests passed. All 7 JavaScript control checks passed. These counts overlap; they are not a count of distinct tests. Coverage includes authorization and CSRF, workspace separation, signed and unsigned events, absent and conflicting identity, display name impersonation, app and connected account changes, stale and future timestamps, original verification comment replay, private and public send checks, retries, reentrant changes during lookups, disabled jobs, uncertainty preservation, blocked shares and followups, existing campaign posts and existing queued messages.

Run the focused Python tests from this checkout with the existing interpreter and network disabled:

```sh
/usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' /Users/ankitmahajan/Developer/replylane/.venv-live/bin/python -m pytest -q tests/test_demo_mode.py
```

The broader run also covered `test_engine.py`, `test_web.py`, `test_public_replies.py`, `test_follow.py`, `test_follow_recovery.py`, `test_follow_reminder_loop.py`, `test_earlier_comments.py`, `test_older_invites.py`, `test_dm_shares.py`, `test_beta.py`, `test_immediate_comments.py`, `test_delete_automation.py`, `test_duplicate_automation.py`, `test_send_preflight_failures.py`, `test_delivery_reliability.py`, `test_worker_recovery.py` and `test_comment_delivery_errors.py`. For JavaScript, import `tests/test_demo_ui.mjs` in Node and await `runDemoUiTests()`.

The subsequent post eligibility fix passed 160 tests across `test_demo_mode.py`, `test_delete_automation.py`, `test_engine.py` and `test_public_replies.py`, with networking denied. New coverage admits untouched skipped webhook receipts while preserving them, and rejects existing or deleted campaign references, pending or completed deliveries, send attempts, public jobs and followup work. Old comments are never replayed.

The demo queue priority correction passed 213 tests across demo, engine, public reply, follow, immediate comment, rate limit and delivery reliability tests, with networking denied. It verifies that an eligible demo runs before the ordinary backlog without changing ordinary job contents or relative order, and that provider pauses and hourly limits still block demo sends.

The subsequent ordinary backlog scheduler passed 615 regression tests with networking denied. It extends prompt handling to ordinary live comments and shares, persists fairness across restarts, and reserves regular turns for catchup work. A private queue snapshot rehearsal confirmed recent comments are selected before old waiting jobs without changing event records or making API requests. Details are in the README operating boundaries section.

## Safe rollout, for a separately authorized deployment

1. Review the isolated diff and create a restorable backup before applying it. Confirm the target source has not changed since the snapshot. Do not copy the isolated test data or credentials.
2. Schedule deployment separately. Apply the additive migration through the normal app startup, with demo mode off. Confirm ordinary campaigns, existing queues and workspace isolation before configuring a demo.
3. The owner enters the username in Settings and selects a dedicated unused post. Keep demo mode off while a new comment verifies the identity. Inspect only whether required provider fields are present, never expose tokens or private webhook bodies in logs or chat.
4. If identity verification does not succeed, leave demo mode off. Do not relax the ID requirement, map by display name or fall back to a keyword. Confirm API support before considering any change.
5. A later explicit activation can use a fresh matching comment. Check the negative cases and pending cancellation on the dedicated post. No live activation or real messages were authorized or performed in this task.
6. Before rolling back to older code, disable demo mode and confirm all demo rules are inactive and no demo jobs remain queued, retrying or sending. Older code does not understand demo authorization tags and must never run with an active demo rule. Preserve accepted and unknown history for manual review.
