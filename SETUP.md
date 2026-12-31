# Connect your wife's Instagram account

The local sandbox works without a Meta account. Complete this guide before expecting any real Instagram messages. Do not paste credentials into chat, screenshots, source control, or the browser console.

## 1. Prepare hosting

Use one always running Python 3.12 application instance with a persistent disk and HTTPS. The included Dockerfile is suitable for a container host. Configure the host to route the public domain to port 8040 and preserve the public Host header.

The dashboard requires the workspace password in live mode. Only the signed Meta webhook, OAuth return, health check, and informational privacy pages are accessible without dashboard authentication. The OAuth return still requires the initiating authenticated browser session and a valid, expiring state value.

Use the same public origin for both the dashboard and Meta callbacks. Private Sites hosting requires platform authentication that Meta cannot supply, so it is not used for this backend.

Mount persistent storage at `/app/data`. Keep exactly one process and replica. Set the hosting health check to `/healthz`. Store secrets through the hosting provider's secret configuration. For local configuration only, copy `.env.example` to `.env`; this file is ignored by Git and Docker.

Required environment settings:

```text
APP_MODE=live
APP_BASE_URL=https://YOUR_DOMAIN
HOST=0.0.0.0
PORT=8040
DATA_DIR=/app/data
APP_SECRET=YOUR_RANDOM_SECRET_OF_AT_LEAST_32_CHARACTERS
ADMIN_PASSWORD=YOUR_PRIVATE_PASSWORD_OF_AT_LEAST_14_CHARACTERS
META_APP_ID=YOUR_META_APP_ID
META_APP_SECRET=YOUR_META_APP_SECRET
META_CONFIG_ID=YOUR_UNIFIED_LOGIN_CONFIGURATION_ID
META_VERIFY_TOKEN=YOUR_RANDOM_WEBHOOK_VERIFICATION_VALUE
META_API_VERSION=v27.0
SEND_LIMIT_PER_HOUR=600
RECONCILE_INTERVAL_SECONDS=300
```

Generate secrets in your own terminal using Python's `secrets.token_urlsafe(48)`, or a password manager. Preserve APP_SECRET across redeployments: it protects the session and encrypts stored Instagram tokens. Replacing it requires reconnecting the Instagram account. Do not use example values as real secrets.

For a remote sandbox before Meta setup, use `APP_MODE=sandbox`, a public HTTPS APP_BASE_URL, an APP_SECRET, and an ADMIN_PASSWORD. The server refuses to bind a publicly accessible interface without a password. Share only the workspace URL and password through a private channel.

### Configuring from another computer

The live workspace includes **Instagram connection → Meta app setup → Enter Meta app details**. After the server is running with HTTPS, APP_SECRET and ADMIN_PASSWORD, enter the Meta app ID, login configuration ID and Meta app secret in this authenticated form. Confirm the workspace password to save. Leave the Meta environment values empty when using this form.

The form stores the Meta settings in `DATA_DIR/meta-setup.enc`, encrypted with a key derived from APP_SECRET. File permissions are restricted to the operator. A saved configuration takes precedence over all four Meta environment settings together. Keep the same APP_SECRET and persistent DATA_DIR across restarts. The app refuses to start if a saved configuration cannot be decrypted.

The app secret is never returned to the browser. The authenticated setup screen displays the webhook verify token so you can enter it in Meta. Setup cannot be edited while an Instagram account is connected. Save the correct configuration before connecting; changing a connected app requires an operator migration or disconnecting, which deletes that workspace's records.

For the first supervised test, the Mac mini can run the live process behind a temporary HTTPS tunnel. Its dashboard remains password protected and its database is separate from the sandbox. The current free pilot controller keeps the Mac awake, has no scheduled shutdown, and restarts the application if that process exits. It still depends on this Mac staying powered on and connected to the internet. The launchd service `com.justcreate.pilot` starts the pilot after user login following a reboot. It does not start before login. A restart of the tunnel changes its public URL, requiring new redirect and webhook URLs in Meta. This is a temporary test arrangement, not permanent hosting. Do not rely on it for an unattended creator workflow or submit a temporary address for a lasting review setup.

## 2. Create the Meta app

1. Open [Meta for Developers](https://developers.facebook.com/) and create an app with the Manage messaging & content on Instagram use case.
2. Connect the app to your business portfolio. Unified Login requires a business portfolio and Facebook Login for Business.
3. In the app dashboard, open the Instagram use case and API setup with Unified login.
4. Create an Instagram Login Compatible configuration. For this pilot, request the account plus `instagram_basic`, `instagram_manage_comments`, and `instagram_manage_messages`. Remove unrelated publishing and advertising permissions where the configuration allows it.
5. Set the redirect URL to `https://YOUR_DOMAIN/auth/meta/callback`.
6. Save the configuration ID and Meta app details using the private setup form, or configure META_CONFIG_ID, META_APP_ID and META_APP_SECRET on the server. Use the Meta app ID and secret, not an Instagram specific app secret from a different login setup. The form also shows your generated webhook verify token.
7. Set the privacy URL to `https://YOUR_DOMAIN/privacy` and deletion instructions URL to `https://YOUR_DOMAIN/data-deletion`. Review those notices and supply the actual operator identity, contact details, hosting, and retention terms before an App Review submission or any customer rollout. The bundled notices describe the household pilot and are not a finished public business policy.

Reference: [Meta Unified Login setup](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/get-started).

## 3. Configure comment and message notifications

1. Set the webhook callback URL to `https://YOUR_DOMAIN/webhooks/instagram`.
2. Enter the same verification value you configured as META_VERIFY_TOKEN on the server.
3. Verify the callback and subscribe to `comments`, `messages`, and `messaging_postbacks`. All three are required for the optional follow check.
4. Configure the access levels required in your Meta dashboard. The Unified Login guide says Standard Access supports testing with people who have a role on the app. Its webhook guide says the required access level depends on the API and field for Unified Login, and that notifications for app users require a published or Live app. The Advanced Access requirement in that table is specifically stated for the other login types. Check your actual dashboard requirements and test real comment delivery before concluding that a tester invitation alone is sufficient.
5. If required, complete business verification and App Review for the permissions actually used. Provide a screen recording of login, post selection, a real test comment, and the private reply. Approval timing is controlled by Meta.

Reference: [Meta webhook requirements](https://developers.facebook.com/documentation/instagram-platform/webhooks/setup), [App Review](https://developers.facebook.com/documentation/instagram-platform/app-review).

## 4. Connect the account

1. Confirm your wife's account is a public Creator or Business account and belongs to a business portfolio she can access.
2. Enable Allow access to messages in Instagram's connected tools settings.
3. Add her professional account as a tester where Meta's setup requires it and have her accept the invitation.
4. Open JustCreate, sign in with the workspace password, and choose Instagram connection.
5. Select Connect Instagram. Your wife completes Meta's official login and shares exactly one Instagram account.
6. The app stores the encrypted token, subscribes the account to comments, messages and button events, and loads up to 50 recent posts. Use Refresh posts when she publishes something new. If it fails, read the visible error and check the app configuration and access levels.

The app follows the token expiration returned by Meta. It does not implement automatic system user token refresh. Reconnect when a token expires, permissions change, or an account moves between business portfolios. Choose the appropriate token expiration in Meta's configuration and monitor it during the pilot.

## 5. Run the first real test

1. Pause the previous tool on the chosen test post. Check Instagram conversation routing so another connected app cannot intercept or duplicate the flow.
2. Create a rule for one existing post. Choose a distinctive test keyword and a harmless link. Activation applies only to comments created afterward.
3. Have a consenting person use a different Instagram account to leave a new top level comment containing the keyword.
4. Confirm the comment appears in Activity and reaches Accepted by Instagram.
5. Ask the person to check their inbox and Message Requests. API acceptance is not proof of delivery, notification, or reading.
6. Test a nonmatching comment, a different person, a repeated comment from the first person, pause/resume, and a restart of the app.
7. Observe the activity log and worker status before trying a higher volume post.

Meta permits one initial private reply within seven days of a comment. Further messages require an eligible user response. The optional follow flow checks the follow relationship after a button response and sends within 24 hours of that response. The documented limit for post and Reel private replies is 750 calls per hour per account; this app reserves at most 600 sending attempts per hour and queues the remainder.

If a result is unknown, check the actual Instagram conversation. Close the item without resending once reviewed. This pilot intentionally does not provide a resend button for an unknown outcome.

Reference: [Private replies](https://developers.facebook.com/documentation/instagram-platform/private-replies), [rate limits](https://developers.facebook.com/docs/graph-api/overview/rate-limiting/).

## 6. Test the follow requirement

Enable **Require a follow** in the post automation before activating it. The final DM and link remain the content to release after verification. Existing rules keep this option off until edited.

The follow editor lets you customize the opening message, opening button label, follow reminder, profile button label, and follow confirmation button label for each post. Messages allow up to 640 characters and button labels up to 20, counting some emoji as two characters. The preview shows the same text used for sending. Restore default wording resets the editor; save to apply it. The profile button always opens the connected Instagram account and the other buttons still check the follow relationship. Edits apply to new comments; conversations already started keep their original wording.

1. In the sandbox, create a rule with Require a follow, send a sample comment, select Not following yet, then Now following. Details appear only after the simulated follow.
2. In live mode, Check connection verifies both the app and account subscriptions. If the control is unavailable, check that comments, messages and messaging_postbacks are subscribed in Meta, then reconnect the account if its subscriptions are missing.
3. Use a consenting account that does not follow the creator to leave the keyword comment. Check Inbox and Message Requests for the opening DM and tap Send me the details.
4. Confirm that only the profile prompt appears. Tap I’m following without following and confirm the details are still withheld.
5. Follow the creator, allow time for Instagram to update, and tap I’m following again. Confirm the final details arrive once.
6. Repeat the button tap and comment to check duplicate protection. Also test an account that already follows the creator; it should get the details after its first button tap.

A comment alone does not grant access to the messaging user profile. A button action starts the follow check; it is never treated as proof of following. The API must return `is_user_follow_business=true`. Missing data or API failures withhold the details and appear in Activity. New follows can take time to appear in Meta's response. Following alone does not resume the flow; the person must tap again. This verifies the relationship shortly before details are sent, not a permanent follow.

## 7. Optional public comment replies

In a post automation, enable **Reply to their comment** and write 2 to 10 different reply options. Add or remove options, preview each one, and save. The option starts off on existing automations. Each reply supports up to 500 characters, counting some emoji as two. The chosen reply appears publicly under the triggering comment after Instagram accepts the opening DM. It does not wait for the follow check to finish. Choose wording appropriate for an opening message, rather than claiming the final protected details have arrived.

JustCreate chooses once per eligible person and post. Random choices can repeat across people. Duplicate notifications and later follow taps do not post additional replies. An edit applies to future comments. Pausing the automation or turning off public replies cancels pending public replies.

Try a sample comment in the sandbox to see the chosen text and its status. Activity shows public replies separately from DMs. A confirmed public failure can be retried with the same wording. An uncertain result must be checked on Instagram, then closed without reposting. The public reply uses the existing instagram_manage_comments permission. For a live test, explicitly enable it on one chosen post with your final wording and comment from a consenting second account. Confirm one public reply appears and the DM flow still works.

The flow uses Meta button templates and the messaging profile endpoint through Unified Login. Sandbox coverage does not prove Meta will authorize the profile lookup or deliver messages for the connected account. Complete the live test before relying on the feature.

References: [User profile](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/messaging-api/user-profile), [Unified Login migration](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/migration), [Private replies](https://developers.facebook.com/documentation/instagram-platform/private-replies).

## 8. Deleting an automation

On the Automations page, choose **Delete** beside the automation and confirm the post shown in the dialog. Choose **Keep automation** to cancel. Deleting stops pending DMs, follow checks, and public replies. A send already in progress may finish. Activity history and anything already sent remain. You can create another automation for that post, but people already contacted will not receive duplicate replies.

## 9. Reply to earlier comments

Save and activate an automation for the chosen post, then choose **Reply to earlier comments** on its card. The preview uses the saved keywords or any comment setting and shows the people who qualify. Check the message preview, then choose **Send to … people**. Opening a preview sends nothing. In the sandbox, the button simulates replies using sample earlier comments.

To filter this batch, choose **Use LINK and LINKS**, or choose **Only these keywords**, enter words or phrases separated by commas, and select **Update preview**. Matching ignores capitalization and checks whole words or phrases anywhere in the comment. For example, `LINK, LINKS` includes “Love! Links please” but excludes “Love this” and “blink”. Review the updated people and count before sending. Changing the filter disables Send until the preview is updated. This filter applies only to the current batch; edit the automation to change future replies. Choose **Use automation settings** and update the preview to restore its saved matching rule.

The comment must still be within seven days when the opening DM is sent. The post itself can be older. Each person is included once per post, using their newest eligible matching comment. People already queued, contacted, or attempted by JustCreate are skipped. Previously skipped comments that were never attempted can be included. The preview checks up to 1,000 comments across ten pages and clearly labels partial results. It expires after 15 minutes or when the automation changes. Eligibility is checked again at confirmation and at sending time.

Replies use the existing message, optional public reply, and verified follow workflow. Activity labels them **Earlier comment**. Pausing or deleting the automation cancels pending replies. JustCreate cannot identify messages sent by another tool, so pause overlapping automations on the selected post. Do not change activation timestamps or delete prior activity to bypass duplicate protection.

## 10. Daily pilot check

The Mac pilot also runs `com.justcreate.maintenance` once per minute after user login. It checks the local application using its configured public Host header. Three consecutive health failures after the startup grace period trigger a verified application restart through the existing supervisor. Restart attempts have a fifteen minute cooldown. A process that ignores graceful termination is stopped after sixty seconds. External Instagram quota pauses and AI memory deferrals do not count as application failures. The maintenance job leaves the tunnel running.

Daily online snapshots are stored in `data/live-pilot/backups`, keeping the latest seven completed snapshots. Each SQLite database is copied with SQLite's backup API and checked before the snapshot is completed. The encrypted Meta configuration is included; the private `credentials.json` key file remains separate and must be preserved. These are local recovery copies, so they do not protect against loss of the Mac or its disk. Check `data/live-pilot/maintenance-status.json` for the latest health result, backup timestamp and any backup error. Use `.venv-live/bin/python scripts/pilot_maintenance.py --backup-only` for an immediate snapshot. Restore into a separate directory and verify it before replacing live data.

Compare a sample of real post comments against Activity, review every unknown or failed item, check connection status, and note time spent troubleshooting. Automatic reconciliation scans at most 1,000 comments per active post each cycle and flags incomplete scans. It is not a guarantee of complete coverage for a viral post.

Keep encrypted disk backups separately from the app secret, and test restoration before relying on the service. The active database retains activity until deletion. Account disconnection deletes workspace records and the saved token from the active database; separately maintained backups must be deleted by the operator when requested.

The live integration and hosting must be tested before calling the service reliable. Sandbox tests verify local processing behavior only.

## Invitations for comments older than seven days

Open an active automation, choose **Reply to earlier comments**, then choose **Older than seven days: invite them to DM LINKS**. Review the comment keywords, edit the public invitation, and select **Update preview**. Only the listed people will be included when you choose **Post invitations**. This requires the existing comments and messaging connection to be ready.

Invitations use public comment replies and are paced at most one per minute in live mode. This pacing is an application limit, not a guarantee against Instagram restrictions. No private reply is sent from the old comment. Once an invited person sends a fresh DM containing the whole word LINKS, JustCreate sends that post’s saved details immediately, without a follow check. The details are snapshotted when you confirm the batch. If the same person has pending invitations for several posts, JustCreate asks them to send LINKS followed by the Instagram post link. It never guesses which product details to send.

The normal 24 hour response window is measured from the incoming message timestamp. Retries do not extend it. Pausing or deleting the automation cancels pending invitations and details. Unconfirmed sends are held for review instead of automatically repeated. This workflow only includes comments Instagram returns in the preview, and each person is included once per post. The preview expires after 15 minutes.

In sandbox mode, post a sample invitation and use **Simulate their DM: LINKS** in Activity to test immediate details delivery. No Instagram messages are sent by the sandbox.

## Instagram rate limits

If Instagram limits API requests, JustCreate shows a cooldown notice. A rate limit does not consume the six ordinary error retries. When Meta explicitly identifies app quota exhaustion, affected requests start recovery after sixty seconds, then two, four, eight and fifteen minutes for consecutive rejected attempts. Meta recovery instructions can require longer waits. A confirmed message resets this sequence. Other quota types remain on the conservative shared policy of at least thirty minutes. Existing provider cooldowns are preserved during deployment. The displayed time is the next attempt, not a delivery guarantee. Repeated button taps and manual retries cannot bypass the applicable pause. The original seven day private reply and 24 hour interaction windows still apply.

The workspace keeps the numeric Meta error code and endpoint category for diagnosis, without logging credentials or raw provider messages. Earlier comment batches are paced to avoid a rapid burst. A failed item remains stopped unless explicitly retried or restored after a confirmed diagnosis; accepted or uncertain sends must never be blindly replayed.


For new comments received by webhook, JustCreate checks the comment timestamp, sends the opening DM and waits for Instagram to confirm it before posting the public reply. These requests normally run without a fixed delay. After a proven app quota rejection, recent app usage and successful message request counts determine additional spacing with a provisional target of 75 percent usage. This empirical pacing is not a Meta allowance. Sparse or stale evidence retains the existing recovery policy. Workspaces using the same app share app pauses and serialized message admission. Other foreground requests retain two seconds of spacing. Backup inbox reads run separately with their own two second spacing, so a slow inbox read can overlap a live reply. Each checks the quota reported for its request type; actual rate limit rejections enforce the applicable recovery policy. Earlier comment openings and older public invitations share a separate bulk queue: one new attempt every five minutes below 50% reported usage, ten minutes at 50% or above, and fifteen minutes at 70% or above. The highest recent call count, CPU time, or processing time percentage across reported scopes determines the interval. Existing conversation steps take priority over this bulk queue. These are provisional pilot settings, not proven production capacity. Usage warnings below 100 percent alone do not delay new comment replies; proven prior exhaustion and enough recent successful requests enable measured message pacing. Paused messages do not consume retries. Backup comment scans can continue when their own quota is available, even while messages are paused. At exhaustion, affected request types pause for sixty seconds, or longer if Meta supplies a recovery estimate. Public replies can continue after a confirmed DM when their quota remains available. The displayed time remains the next attempt time.

A temporary rejection after a successful follow check preserves the pending response. A recent positive check can be reused for less than one minute; after that, the relationship is checked again before details are released. A fresh button tap requests a new check while preserving any retry delay. Confirmed responses are not repeated. Unknown delivery outcomes still require checking the Instagram conversation.


## Hosted Reel scripting

Set `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` in the ignored local `.env` or the deployment environment loaded by the app. Restart the app after environment changes. These keys power Reel scripting only. The fixed model route is Claude Sonnet 5.5 as primary and OpenAI GPT 6.1 Terra as fallback. The UI never receives a key. If the primary key is unavailable, the configured fallback can still draft; if neither provider is available, the creator can retry later or choose an editable starter.

The route has at most two Claude attempts and one OpenAI attempt, with a 45 second request budget. Long provider cooldowns go directly to fallback. Operational logs record sanitized outcome codes only. Configure both providers for launch, and monitor failed attempts and fallback use. Existing review, version saving and explicit approval are required before any sharing copy is available. See the Reel scripts section in README.md for the exact timeouts and validation behavior.
