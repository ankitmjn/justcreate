# Processing and operations

## Application

Python and Flask serve a buildless HTML, CSS, and JavaScript dashboard. Waitress handles HTTP in one process. SQLite uses WAL mode and foreign keys. One background thread processes the persistent queue and periodically checks the connection and reconciles comments. This design keeps the household pilot simple and deployable on ordinary container hosting.

Files are grouped by behavior: `web.py` owns the authenticated API and Meta entrypoints, `engine.py` owns rules and processing, `meta.py` owns Meta requests and token encryption, and `store.py` owns persistence. `static/` contains the dashboard. No account credentials are embedded in the browser bundle.

## Ingestion

The public webhook verifies the HMAC signature over the exact raw body before parsing JSON. Every valid comment is persisted before an HTTP success response. A unique account and comment constraint makes webhook replays harmless. The account must match the configured single creator account.

Matching uses Unicode normalization, case folding, and word boundaries. The alternative any comment trigger accepts new text comments. Old comments, nonmatching comments, comments from the creator, and comments without an active rule are recorded as skipped. Each post has at most one rule. A partial unique index reserves a reply per account, post, and commenter across queued, retrying, sending, blocked, unknown, accepted, and manually resolved states.

The event stores a snapshot of the message when the comment matches. Editing the rule affects future comments. Pausing cancels pending queued work. Resuming establishes a new activation timestamp. An API send already in flight may complete when a user pauses; the UI must not promise cancellation of a request Meta already received.

Deleting an automation requires an authenticated, CSRF protected DELETE request with explicit confirmation. The operation lock waits for an active send to finish. An immediate database transaction cancels pending DMs, follow interactions, and public replies before removing the rule. Sent and uncertain outcomes, activity records, and duplicate reservations remain. Stale sending rows become uncertain outcomes for manual review. The post can receive a new automation, but previously contacted people remain protected from duplicate replies.

Schema version 3 adds follow_copy JSON to rules and events. It stores both follow messages and all three button titles per post, with a complete snapshot taken at comment ingestion. The editor defaults and sender fallback share one definition. Existing rows with an empty object preserve the prior wording. Server validation rejects empty text, unsupported control characters, and lengths above 640 for messages or 20 for button titles using UTF16 units, matching the browser counters and maxlength. Button payloads and the creator profile destination remain controlled by the application.

## Sending

The worker atomically claims one due event with an immediate SQLite transaction and persists a rate reservation before any API operation. A rate reservation survives a restart. Private replies are limited to 600 attempted sends per rolling hour, below Meta's documented limit, with further throttling respected through API errors.

For live replies, the worker fetches the original comment timestamp before sending and verifies that the rule is still active. This prevents a delayed or repeated webhook notification from turning an old comment into a new eligible request.

An explicit transient API rejection receives a delayed retry with bounded exponential backoff. Six unsuccessful automatic attempts produce a visible failure. A confirmed failure can be manually retried while the connection is healthy. Authentication and permission failures block processing until reconnection.

Network ambiguity and missing message confirmations produce an unknown outcome. A stale sending claim after a restart also becomes unknown. These states are held for manual review, preserving duplicate protection. This is deliberately conservative and does not claim exactly once delivery from an external API.

## Monitoring and recovery

The worker updates a heartbeat and checks account and webhook subscription health at most once every thirty minutes automatically. Manual connection checks remain available. Reconciliation rotates through active posts and ingests eligible missing records through the same deduplicating pipeline. Each pass reads at most six pages total, or two at 70 percent recent quota usage. Per post cursors and activation generations persist across restarts; one post cannot monopolize the page budget. Scans run no more often than five minutes below 50 percent usage, ten minutes at 50 percent, and fifteen minutes at 70 percent. The configured interval can make these waits longer. Each post is still capped at ten pages, with an incomplete coverage warning. Expired cursors restart the affected post. Missing webhooks can therefore take multiple passes to recover. Outages, missing permissions, and API rate limits can prevent reconciliation.

The dashboard distinguishes API acceptance, waiting, explicit failure, connection blocking, and uncertain outcomes. It does not label API acceptance as delivery. Connection and delivery incidents do not yet have external alerts. Opted in brand enquiry and payment push notifications run in a separate worker. Recovery yields to live work between pages and runs only when the foreground queues are idle.

## Security and access

Live mode requires HTTPS, a private workspace password, and a strong server secret. Sessions use HttpOnly, SameSite cookies with Secure enabled for HTTPS. Mutations require a session CSRF token and same origin checks. Host validation prevents unintended hostnames from reaching the workspace. Login attempts are limited per observed source IP; behind a reverse proxy this conservative limit may apply to all visitors together.

Meta login uses an expiring, single use OAuth state bound to the initiating browser. Tokens are encrypted using a key derived from APP_SECRET. Keep that value stable and separate from database backups. The app handles token expiration by blocking and requiring reconnection. Automated token refresh is not implemented.

The privacy and deletion routes are factual household pilot notices. Complete operator details and review them before requesting public app access. There is no public signup, account sharing system, or multi customer authorization model.

## Known limits

1. Account connection and webhook subscriptions are verified for the pilot. Real DM delivery and the follow lookup still require an end to end Instagram test.
2. Exactly one process, replica, and connected Instagram account are supported.
3. The pilot uses temporary HTTPS hosting. A stable public address is needed for ongoing use.
4. Reconciliation is bounded, and very large posts can exceed its coverage.
5. Up to 50 recent media items are loaded per refresh.
6. The activity view shows the most recent 100 events. The database keeps all records until workspace deletion.
7. Connection and queue alerts appear in the dashboard, without external notifications.
8. Private replies can enter Message Requests and remain unread even after API acceptance.
9. Story triggers, scheduled followups, billing, and AI are outside this pilot.

## Future changes supported by evidence

Before expanding to paid users, replace the single process assumptions with a managed database and external queue, add proactive notifications, implement token lifecycle handling for the chosen Meta configuration, measure reconciliation coverage, and add authorization for individual customer workspaces. Preserve the event states and uncertain outcome policy when changing infrastructure.

## Explicit earlier comment previews

An earlier preview can store an optional keyword override, applied to both recipient selection and confirmation without changing the saved automation. Filtering reuses the stored comment snapshot. Every filter change creates a revision that must accompany send confirmation, preventing a stale tab from confirming a different recipient list. Restoring the saved matching rule also changes the revision. Filters retain the original preview expiry and all date, duplicate, account, rule and activation checks.

Schema version 5 adds expiring earlier comment previews and an explicit preview reference on queued events. Preview scans use bounded, paginated reads without changing activation timestamps or sending messages. Confirmation requires the saved account and rule version, recomputes eligibility in an immediate transaction under the send operation lock, and persists a single idempotent result. Previously skipped events can only be reused when there is no evidence of an attempted DM, public reply, or follow interaction. The worker requires a confirmed preview for the same account, post, rule, and activation generation before allowing an earlier creation time. The seven day send limit still applies, including a fresh comment timestamp lookup. Public replies and follow checks use their existing queues. Unconfirmed previews expire after 15 minutes; starting another preview clears expired drafts and replaces the same rule’s draft. Confirmation removes the temporary comment list. Disconnect removes all previews.

## Duplicating automations

Duplicate opens the editor with the source settings and no destinations selected. Selecting, deselecting, or clearing destinations preserves draft edits. Activation posts to the authenticated, CSRF protected `/api/rules/<id>/duplicate` endpoint. It accepts a `media_ids` list of 1 to 100 distinct destinations and returns `copies` with their rule and media IDs plus a count. The original single `media_id` request remains supported. Mixed formats and repeated IDs are rejected.

Source lookup, all destination checks, and every insertion share one immediate transaction and the send operation lock. A destination with any existing automation, including a paused one, rejects the entire batch instead of overwriting it or leaving partial copies active. Unexpected insertion errors roll back the transaction. Repeated and overlapping submissions cannot create another copy on the same post. Duplication makes no Meta requests and leaves existing sending limits in place.

The copy gets a new rule ID and activation time. Keywords, matching mode, DM, link, follow requirement, editable follow messages and buttons, and public reply settings are copied and validated. Activity, pending sends, delivery identifiers, earlier comment previews, and activation history are not copied. The existing worker handles only newly eligible comments for the new rule; earlier comments still require a separate preview and confirmation.

## Optional public comment replies

Schema version 4 adds public_reply_enabled and public_reply_options to rules, defaulting to off and an empty list. The creator supplies 2 to 10 distinct replies, each within the product limit of 500 UTF16 units. At eligible comment ingestion, one option is selected using secrets.choice and saved in a public_replies row keyed by event ID in the same transaction. Duplicate notifications cannot select or enqueue a second reply. Existing comments are not backfilled.

An incoming button event takes priority over public replies. Scheduled inbox scans yield to the public acknowledgement immediately after the opening DM. If Instagram rejects the public write with code 100, one read of the original comment checks availability. Only a lookup returning code 100 and subcode 33 closes the task as skipped. Other errors retain the original failure. No diagnostic read triggers a second public write.

The public task waits for a confirmed opening DM message ID, including the opening message in a follow flow. It then uses Meta POST /{comment_id}/replies with a message and requires a returned comment ID. Public and DM results remain separate. A public comment permission failure does not stop an otherwise working DM flow. Both use the durable sending allowance, bounded retries, operation lock, and a conservative seven day eligibility window. Public failures can be retried independently. Uncertain outcomes and interrupted sends require review and can only be closed without reposting. Pause or disabling public replies cancels pending public tasks. Edits affect future comments, while queued tasks retain the selected text.

Version 15 repairs public reply dependencies locally, including during cooldowns and startup. An untouched acknowledgement becomes `not_sent` when its opening DM is failed, blocked, unknown, or resolved without a message ID; a cancelled or skipped opening closes it as skipped. Only resumed DM work or a confirmed opening can reactivate `not_sent`. Explicit rule cancellations and attempted public writes are never revived by this repair. Public invitations remain independent because they intentionally precede the DM. DM completion and dependency updates commit together.

Private reply rejections with subcode 2534023 and code 100 or negative one are skipped as already answered, without claiming local delivery. Code 100 with subcode 33 is skipped only in a comment lookup or private reply context and reports inaccessible comment access without asserting deletion. Normal conversation sends, profile reads, and unrelated failures retain their existing handling. Startup reclassifies only exact legacy error messages on failed initial comment flows with no confirmed message ID; uncertain sends and later follow steps retain their original outcomes.

Reference: [Meta comment moderation](https://developers.facebook.com/documentation/instagram-platform/comment-moderation). Real posting still requires a consenting live test; sandbox and mocked tests do not establish delivery on Instagram.

## Optional follow requirement

Schema version 2 adds an opt in rule flag and snapshots it on each matching comment. Existing automations retain their behavior. The initial private reply contains a button, never the protected details. Accepted opening messages move to Waiting for person. Only the final details message increments the accepted count.

Signed message and postback webhooks bind the account, sender and opaque event ID. Their message IDs are hashed for persistent deduplication. Unrelated messages, echoes, deleted messages, wrong recipients, stale or future timestamps are ignored. Pending interactions survive restart and taps during a send. Multiple pending taps coalesce into one check.

For signed postbacks without a message ID, the receipt uses the account, sender, opaque card event and provider timestamp. The latest postback diagnostic contains only arrival time and presence or acceptance flags.

The gateway normalizes signed messaging events from the messaging array and messages or messaging_postbacks changes before workspace dispatch. It logs only a hashed account reference, time, route status and event types. Pending taps take priority between comment pages. A matching inbound label wakes a conversation lookup without authorizing a send. Below 50 percent recent quota usage, backup checks run every thirty seconds for cards less than three minutes old, and every two minutes for older cards. At 50 percent these intervals become one and three minutes, at 70 percent two and five minutes, and at 85 percent five and ten minutes. Signed text hints can expedite recovery, coalesced to at most one scan every ten seconds, thirty seconds at 70 percent, or sixty seconds at 85 percent. Verified button webhooks still wake foreground processing directly. Scan timestamps survive restart. The live worker can check the 50 most recent Instagram conversations for waiting cards sent within the last day. It reads up to four changed matching threads per pass, looking at ten messages in each. Recovery requires the account and sender, the exact outbound card ID, and uninterrupted replies equal to the saved button label. Typed replies that match exactly can also qualify. Only replies after feature activation are eligible. The scan saves hashed thread identifiers and timestamps, discards retrieved text, and queues receipts through the normal follow check. Paused, deleted and uncertain sends remain excluded.

The worker queries is_user_follow_business for each eligible interaction and requires a literal boolean true before releasing the snapshotted details. The follow state is never inferred from button text or a profile visit. Every subsequent message is constrained by the incoming event time plus 24 hours, with another pause and window check after the profile lookup. The seven day comment window applies only to the initial reply. New user interactions may continue an existing flow later. No HUMAN_AGENT tag is used for automation.

The same durable queue, rate reservations and uncertain outcome policy cover the opening, profile prompt and final DM. An uncertain send cannot be retried by a button tap. A follow flow that has sent an opening retains its person/post reservation even if a later check fails. Pausing cancels waiting flows; resuming does not revive them. Disconnect deletes interaction records too. The sandbox exposes simulated follow actions; live mode rejects those endpoints.

## Older comment invitations

Schema 7 adds the preview action and invitation text, plus a persistent `dm_requests` receipt and delivery queue. The same preview revision protects keyword, action, and copy changes. The older comment cutoff is frozen at preview creation so confirmation cannot include newly aged comments that the user never reviewed.

Confirmed invitations create `older_invite` events with a details snapshot and a queued public reply. The existing private reply worker excludes this source. Public invitations require a confirmed preview, the connected account, and the same active rule generation. They do not inherit the ordinary public acknowledgement setting or its seven day cutoff. They share the persisted bulk attempt budget with earlier private replies, as well as the account sending allowance.

The signed webhook handler accepts only fresh plain text LINKS messages from a person with an invitation that has started posting. It rejects echoes, quick replies, wrong recipients, missing identifiers, and expired or implausible timestamps. Receipt IDs bind account, sender, and message ID. The worker requires an accepted public invitation before responding, binds details to the correct post, and sends through a recipient ID, never an expired comment private reply. Ambiguous requests receive a request for the post link. Details bypass the main automation’s follow gate.

Each send is reserved before calling Meta. Retry and crash recovery retain the original inbound timestamp. Unknown outcomes are never automatically replayed. Pause, edit, delete, disconnect, and outbound operations share the process operation lock. Disconnect also deletes the DM receipts. The implementation assumes one worker process, as does the existing pilot queue.

## Shared Meta rate limit recovery

Meta rate errors are marked separately from ordinary transient failures. The response records numeric code, subcode, endpoint category, a cooldown deadline and a bounded Meta trace identifier when provided. Tokens, person IDs, request bodies and raw provider errors are excluded. Every outbound worker and the Meta HTTP client check applicable persisted cooldowns, including dashboard reads.

A code 4 rejection with an exhausted app usage header and no conflicting business header is assigned to the app quota. Recovery starts after sixty seconds without a longer provider instruction. Consecutive rejected recovery attempts wait two, four, eight and then at most fifteen minutes. Retry After and business recovery hints can make any interval longer. A confirmed message resets the rejection sequence; unrelated successful reads do not. A blocked local request neither calls Meta nor increments the rejection sequence. App quota rejections do not pause routes governed by a separate business quota.

Unknown or conflicting rate limit types retain the shared conservative policy: at least thirty minutes, or longer when Meta requests it. Existing shared provider cooldowns retain their exact deadlines across deployment. These are retry policies, not predictions of when Meta restores access. Rate limited attempts remain queued and do not consume ordinary failure retries. Expired comment and interaction windows remain enforced. Earlier comment openings follow adaptive bulk pacing and follow responses take priority. Ordinary transient failures retain their last safe error when retries are exhausted.


## Delivery recovery checkpoints

Foreground Meta requests share a lock per workspace. For a new comment received by webhook, the first timestamp lookup, opening DM and public acknowledgement run without a fixed interval. Each request checks its applicable cooldown, records usage, and updates the persisted request time. The public acknowledgement still requires the opening message ID. Other foreground requests retain a two second interval. Usage warnings do not reserve additional DM slots or impose minute long waits. The backup inbox scan uses a separate HTTP session and lock. It spaces its requests by two seconds and yields to recent foreground starts. Live requests can proceed while the scan is in flight. Verified interaction receipts wake the foreground worker, which alone processes automated replies. This pilot supports one worker process only.

Earlier comment openings and older public invitations share one persisted attempt timestamp. They wait five minutes below 50 percent recent usage, ten minutes at 50 percent or above, and fifteen minutes at 70 percent or above. The largest reported call count, CPU time, or processing time percentage across app, page, and business scopes determines this bulk interval. Samples older than an hour do not determine the interval; this does not clear a saved cooldown or imply provider quota recovery. Legacy bulk timestamps remain honored across restarts. Incoming DM requests run before opening work. Follow checks take priority within the comment queue, then webhook comments and shared Reels, then recovered comments, then explicitly requested earlier comment batches. New live comments and ordinary public acknowledgements do not inherit the bulk delay.

Meta responses, including rejections, record numeric usage separately for app, page, and business quotas. Headers teach each endpoint category which quota applies. Defaults reflect observed pilot responses: app for messages, business and page for comment reads and public replies. A business use case header takes precedence over an app header on the same response. Both remain visible in numeric telemetry. At 100 percent reported usage, only affected routes pause for sixty seconds, or longer if Retry After or Meta's business recovery estimate requests it. Below 100 percent, usage warnings reduce optional background scans but do not block foreground sending. A quiet sample from another quota cannot erase an active pause. This retry policy does not guarantee when Meta restores capacity.

Unknown rate limit types retain the shared provider cooldown. Existing shared deadlines remain unchanged; newly identified app quota rejections use the scoped recovery policy above. Startup migrates only historical application generated proactive pauses: warnings below exhaustion stop blocking work, while exhausted quota pauses retain their original deadline under the corresponding scope. Only queued or retry rows scheduled at the exact old local deadline are made eligible for reevaluation. Attempt counts, unknown outcomes, confirmed sends, provider rejections and unrelated retry deadlines remain untouched. A local scoped deferral cannot create a global provider cooldown or consume an ordinary retry. Successful sends keep their confirmation even if their response starts a quota pause.

Schema version 8 adds a pending follow response checkpoint bound to the original inbound action. If a confirmed send rejection occurs after a successful follow lookup, the worker resumes that response rather than starting the conversation again. Positive follow decisions are reused for less than 60 seconds, then checked again before releasing details. Negative decisions may resume the withheld details prompt within the original interaction window. A fresh action invalidates that saved decision without bypassing retry delays. Confirmed sends clear the checkpoint. Unknown outcomes remain held for review and are never replayed automatically.
# Creator invoice storage and lifecycle

The invoice module uses separate additive tables in the existing mode specific SQLite database: invoice_profile, invoice_series, and invoices. Instagram disconnects clear Instagram records and settings but leave invoice records intact. Existing account and automation tables are not migrated by the invoice module.

Creator profiles, signatures, source messages, document fields, creator snapshots, payment history, and generated PDFs are encrypted using Fernet with a domain separated key derived from APP_SECRET. Identifiers, invoice numbers, lifecycle state, version counters, and timestamps are database metadata. These endpoints inherit workspace authentication, CSRF checks, origin checks, host validation, and no store response headers. No invoice asset is written to the public static directory.

Draft batches validate together before being inserted. Client generated UUIDs make retries safe. Edits use version counters to reject stale writes. Issuance runs in a SQLite BEGIN IMMEDIATE transaction: validate the draft and current profile version, choose the configured financial year series, render the PDF from a creator snapshot, advance the sequence, and commit the encrypted document together. A rendering failure rolls the transaction back. Repeated issuance returns the existing invoice. Issued documents cannot be edited.

Monetary values are calculated with Decimal and stored as integer paise in derived totals and payment entries. The agreed item prices can include tax or exclude it. For CGST plus SGST, component rounding preserves the exact total tax. Cash and withholding are separate entries; together they settle the outstanding invoice amount. Payment identifiers prevent duplicate retry entries. Reversals are recorded without erasing history. A voided invoice retains its original stored PDF; its download is visibly marked void using the original creator snapshot.

The frontend supports multiple manual drafts, line items, a live HTML preview, saved PNG or JPG signatures, immutable issued details, payment recording, searching, filtering, and draft archiving. Preview calculations are provisional; the server validates and calculates all persisted amounts. Source messages are reference text only. There is no AI extraction, automatic sending, payment processing, or autonomous payment reminder job.

The PDF renderer uses bundled ReportLab fonts and escapes all user supplied paragraph content. Drafts and sandbox PDFs are labeled accordingly. Uploads are limited to PNG or JPG images under 900 KB and 8 megapixels, normalized into a bounded PNG with metadata removed. The signature selected for each issued invoice is retained in its encrypted creator snapshot.



## Measuring delivery capacity

Schema version 9 adds bounded numeric request measurements for the existing Meta HTTP client. Each actual HTTP request records its start and completion time, a generic endpoint category, method, whether it was a send, elapsed milliseconds, HTTP status, and numeric usage metrics. Request URLs, account IDs, tokens, message content, and raw response bodies are excluded. Local cooldown deferrals do not count as HTTP requests. Records expire after seven days and are capped at 20,000. Measurement failures must not replace a confirmed send result.

A full comment workflow requires two calls to start, two for the first follow check and response, and two more if the person follows and taps again. The optional public reply adds another call. Background health checks and reconciliation also consume capacity. The observed app processing time quota can bind before the call count quota. Usage deltas are measurements of shared quota at response time, not an exact billing cost attributable to one endpoint; rolling expiration and other requests can affect them.

Before external customer onboarding, separate account queues and credentials, enforce a shared app budget plus account and endpoint budgets across workers, reserve capacity for inbound conversations, isolate bulk recovery, and test representative bursts and provider failures. A fixed delay and a per worker lock are insufficient for multiple workers or creators. App Review for other businesses and durable hosting also remain launch requirements.

## Business plans and reminders

`business.py` registers authenticated, CSRF protected `/api/business` routes after invoices and the brand inbox. Its tables are added to the existing campaign database. Plan, task and preference payloads use the invoice service encryption key. Plan saves require both the plan version and partnership version. Agreed fee updates and unique invoice links commit together. Currency changes in either editor reject existing INR links when the requested currency is different.

Forecast calculations use Decimal and integer minor units with half up rounding. Inclusive GST preserves the original invoice total to the minor unit when the fee basis is unchanged. Agency treatment distinguishes a deduction before invoicing from a separate expense. TDS never uses GST in its calculation base. Forecast settings are independent of the immutable invoice snapshot. Confirmed invoice balances derive from the existing payment and reversal ledger on each read.

Reminders are derived from current invoices, open campaign dates and explicit custom tasks. Read state is keyed by deadline and urgency phase, so becoming overdue can create a new unread notification. Snooze state uses a stable deadline key across phases. No persisted notification body can become stale after an invoice is paid. Removed and closed campaigns stop contributing campaign reminders, while issued invoices retain their independent payment obligations.

The business digest worker is independent of local model inference and shares the Gmail connection lock with connection changes. Preferences bind permission to the current mailbox. The worker sends only to that same mailbox, after the configured local hour. An atomic unique day and account claim is committed before sending. Startup converts an interrupted claim to uncertain, and every recorded attempt prevents another attempt that day. Token acquisition happens before the claim so a temporary authorization failure cannot consume a send without making a provider request. No business digest is sent in sandbox mode or before explicit enablement in the application.

Validation covers financial examples, rounding, invalid inputs, competing plan saves, invoice linking, partial payments, reversals, completion, snooze transitions, mailbox changes, concurrent digest claims, provider failures, interrupted delivery and existing workspace security checks. Browser checks use isolated sample data.


Delivery health separately counts queued, retrying and sending DM work, including direct message requests. People waiting for a button tap are excluded. Follow checks use the inbound interaction time when measuring queue age. The dashboard reports delayed replies when queued work is blocked by a cooldown or the oldest request has waited at least one minute, even when the worker heartbeat is healthy. This view uses local records and makes no additional Meta requests.

## Device push and installable web app

`push.py` uses the established pywebpush library and a persistent VAPID key. A single encrypted SQLite device registry is shared by the beta gateway; individual workspace services derive their candidates only from their own brand and invoice ledgers. The registry binds a browser endpoint to one current workspace. Subscription mutations require authenticated, same origin, CSRF protected requests. Browser permission alone does not enable a workspace. Signing out revokes this device, and inspecting a subscription from a different workspace disables its previous binding before a fresh opt in.

The push worker runs independently every 30 seconds and uses the brand worker stop event for suspension and shutdown. New enquiries are restricted to newly captured, recognised campaign threads within the past day and after that device enabled enquiry alerts. Payment candidates are recalculated from current reminders before delivery; read and snoozed reminders and settled balances are excluded. Delivery keys contain device, workspace and event identity. Payment events include deadline and phase rather than notification body text.

Each attempt is durably claimed before HTTP. Confirmed temporary provider errors receive bounded retries, with at most four attempts. Expired registrations are disabled. Timeouts and interrupted attempts are recorded as uncertain and are not automatically retried. Accepted notifications are not claimed as phone delivery. Payloads are general, have a five minute expiry, and open a scoped destination that the frontend checks against the authenticated workspace. All endpoint requests require HTTPS on supported browser push service hosts, prohibit redirects, and have a ten second timeout.

`/sw.js` and `/manifest.webmanifest` stay public through the gateway, including after sign out. The service worker caches only the public offline document, its CSS and logo assets. It never serves cached workspace HTML or API results. Updating a worker does not force reload a creator's unsaved work. Native notification permission is requested only after tapping Enable notifications.

Back up `push.sqlite3` with the root data directory and retain the server secret. When fulfilling workspace deletion requests, also delete that workspace owner's rows from `devices` and `deliveries` in the root push registry, alongside the workspace files and applicable backups.
