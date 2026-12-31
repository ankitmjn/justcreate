# JustCreate Meta access and quota investigation

## Current preparation status, December 30, 2026

Later on December 30, the active Instagram webhook callback was repaired to match the current pilot origin. The owner's live connection check now reports follow_ready true and no health warning. Automation rules were unchanged. See [repair evidence](data/webhook-repair-20261230/README.md). The separate OAuth redirect, permanent origin and policy hosting requirements remain unresolved.

The Meta app is now named JustCreate. Its portfolio remains Replylane, and business verification is In review. These observations supersede historical naming and verification statements below. App Review draft 41572604388993256 is still not submitted. Meta One remains on hold.

Updated reviewer instructions were saved and verified after reload. The three Instagram permission descriptions are saved, but genuine recordings and dedicated reviewer access remain missing. Public policies now return 404 because the Railway trial expired and its latest deployment was removed. A prepared restoration source is saved, but it is not deployed. The reviewer tunnel no longer resolves, and the Facebook Login redirect allowlist still points to an older pilot tunnel. Data processor records and confirmation of prefilled legal answers remain outstanding.

See the [December 30 preparation packet](data/meta-app-review-20261230/preparation.md) for evidence, the recording runbook, processor worksheet, prepared source and exact remaining gates. Historical successful hosting checks below are not evidence that the policies are currently available.

## Webhook restoration and delivery pacing, December 19, 2026

The Mac recovery changed the pilot origin to https://ports-vegetable-exercise-grip.trycloudflare.com. Meta still had the previous tunnel callback, whose hostname no longer resolved. The Instagram subscription was corrected through the authenticated Meta dashboard, retaining the existing verification token and comments, messages and messaging_postbacks subscriptions. Meta's comments webhook test succeeded at 08:06:48 UTC. A subsequent API read confirmed the active new callback, and real webhook receipts resumed. This does not update unrelated OAuth redirect settings or make the temporary tunnel a permanent address.

The outgoing quota problem continued independently. At 08:10:46 UTC, a scheduled message request returned HTTP 403, code 4, app total_time 103, call_count 17 and CPU 0. Business usage was 1. The preceding successful recovery burst contained 35 HTTP 200 message responses between 07:35:58 and 07:40:37 UTC. Publishing the app on December 18 did not eliminate this observed limit. Provider trace: AclznWAeomU_gRmJe6XS_Fx.

The live worker was updated at 08:11 UTC after 246 relevant tests passed under the production Python 3.12 runtime. Following a proven app quota rejection, it now spaces messages using recent app usage and successful message request counts, with a provisional target of 75 percent. This is a conservative queue pacing policy, not a disclosed Meta message allowance or a verified increase in capacity. Sparse evidence keeps the existing recovery policy. Existing provider deadlines take precedence, and queued work remains queued without consuming retry attempts during a local pacing pause. Workspaces using the same Meta app share app quota pauses and serialized message admission. Business quota pauses remain local to the affected workspace.

A separate recovery defect was corrected: queued live messages previously starved the backup comment scan even while the DM quota prevented those messages from sending. Bounded comment recovery can now continue during a message pause. Connection checks also reject a webhook URL mismatch instead of treating subscribed fields alone as a healthy callback.

The deployment preserved automation rules and all seven previously uncertain events. Five workspace health checks passed after restart, using the same repaired public address. Local tests invoke mocked providers only. Live recovery verification and bounded outage comment recovery evidence are in data/webhook-quota-repair-20261219. Fresh accepted message IDs must be observed before claiming that outgoing delivery has resumed or that pacing is sufficient for campaign demand.

The final recovery tally is 178 eligible comments queued, and the followup scan covered the outage window on all 12 active posts returned by Meta. At 08:17 UTC, 42 new webhook events had arrived, all five workspaces were healthy, and outgoing messages remained paused until 08:25:46 UTC. No accepted outgoing message after deployment had yet been observed. The sanitized support evidence is data/webhook-quota-repair-20261219/quota-support-evidence.json.

The remaining production access work is still App Review and business verification as documented below. Meta's current Unified Login documentation confirms the configured API host and token family. It describes Advanced Access as necessary for clients without app roles, but does not promise that approval increases this particular app processing allocation. The capacity question for Meta remains why valid Unified Login messages exhaust app processing after roughly 30 to 35 successful requests per hour and whether this allocation is correct. Do not change token families or claim a larger quota without confirmed support guidance and observed throughput.

Updated on December 19, 2026. This file records verified API evidence and the remaining Meta dashboard work. App Review approval has not been submitted or obtained by this investigation.

## Legal entity selected, December 19, 2026

The owner clarified that JustCreate should use their existing Kailash Developers LLC, registered in Pennsylvania, United States. This supersedes the earlier statement that no registered business was available. The legal name and jurisdiction are supplied by the owner; the registration documents have not yet been independently checked.

The verification draft should use Kailash Developers LLC as the legal business name and United States as the country. JustCreate remains the product name. The business address, phone number, contact email and supporting records are pending. No legal entity details have been entered into Meta yet because local browser access is disabled in Work settings. No legal verification submission or legal entity mutation was made in that work. The separate webhook correction on December 19 is recorded above.

When browser access resumes, continue the existing verification for portfolio 1708004417667581 and App Review draft 41572604388993256. Check the actual United States form and use the precise LLC details from supporting records. Align the public policy operator identity and the data controller declaration with the confirmed entity. Do not invent a new business, claim verification, or infer quota improvements from this choice.

## Verified connection and access

The connected account uses a valid Business Integration System User token for the configured app. The token has instagram_basic, instagram_manage_comments and instagram_manage_messages. The API host and private reply endpoint match Meta's Unified Login documentation.

A separate app permissions request returned HTTP 200 and reported all three permissions as unapproved. Token permission grants and App Review approval are distinct. The account can have a valid token while the app lacks approval to serve unrelated businesses.

Business verification status remains unverified. On December 18, 2026, the authenticated dashboard confirmed that the app was successfully published after the privacy policy URL was saved. Publishing is separate from App Review approval and does not establish that the quota issue is resolved.

## Publication and review draft, December 18, 2026

The owner explicitly approved Tech Provider enrollment after Meta's irreversible classification warning. Enrollment completed. App ID 41012272621693105 remains named Replylane, and business portfolio Replylane has ID 1708004417667581. The product shown to creators is JustCreate.

The public privacy and terms URLs are saved as https://justcreate.up.railway.app/privacy and https://justcreate.up.railway.app/terms. The existing JustCreate icon, Business and pages category, and Website platform at https://justcreate.up.railway.app/ are also saved. The public pages are served directly by the existing Railway function. The creator workspaces still run on the Mac mini.

App Review draft 41572604388993256 requests instagram_basic, instagram_manage_comments, instagram_manage_messages and public_profile. Detailed descriptions for the three Instagram permissions and preliminary website reviewer instructions were saved. The draft explicitly says dedicated review credentials and a genuine recording are still required. Meta recognizes the required instagram_basic and instagram_manage_comments API test calls as Completed. No compliance agreement checkboxes were accepted, and the request was not submitted.

At that time, the owner said the business was not registered and no separate Instagram test account was available. The December 19 clarification above identifies an existing Pennsylvania LLC to use instead. Business verification remains Unverified. Meta's current documents guidance requires evidence of the legal business name and business address or phone, and states that business registration must be proven. Do not invent legal registration details.

Remaining requirements are business verification, accurate data handling answers, permitted use acknowledgements, a stable isolated reviewer workspace, and a genuine recording with a consenting separate test participant. The data handling form asks for the legal data controller and country, processors and their processing countries, national security disclosure history, and processes for public authority requests. Cloudflare provides the HTTPS tunnel and must be accounted for as a processor. No processor record or unsupported legal answers were submitted.

The public deletion page at https://justcreate.up.railway.app/data-deletion works and is linked from the privacy page, but Meta's separate deletion instructions setting still rejects it as an invalid URL. A crawler rule was corrected to allow the policy paths. Railway verifier 4a0ef874-a8ad-47be-aca9-9f12a96a9ae6 passed for deployment 5127055f-29e4-4223-ab27-35c37e4e5432, confirming HTTP 200 HTML responses with a Facebook crawler user agent and explicit allow rules for all three policy paths. Meta still rejected the deletion setting after that change. The field is left empty; no success is claimed for this setting.

Screenshots, draft materials and status are saved in data/meta-app-publish-20261218. Publication and enrollment do not demonstrate an increased processing allowance. No quota improvement has been verified.

## Verified quota evidence

At December 18, 2026, 16:47:48 UTC, POST /v27.0/{instagram_account_id}/messages returned HTTP 403 with Meta error code 4. Its X App Usage metrics were call_count 17, total_cputime 0 and total_time 102. The most recent business usage metrics were 1 for all three values.

In the preceding hour, the owner workspace made 45 message requests: 43 returned HTTP 200, one returned HTTP 400 and one returned HTTP 403. Their median client observed duration was 3.425 seconds and their total client observed duration was 133.448 seconds. These durations include network overhead and are not Meta's internal processing accounting.

The owner workspace also made 50 inbox reads with 157.130 seconds of total client observed duration. Other reads and public replies were present. The second connected workspace made health reads but no DM requests in that hour. Only message responses in this sample included the app usage header. Header absence does not establish whether another request contributes to the same internal accounting.

After the limiter rollout, four queued DMs and four public replies were accepted in about 30 seconds. There were no inbox scans in this final sequence. Meta then returned the code 4 rejection. Therefore the current issue cannot be explained solely as a burst of background polling in that sequence, although earlier requests may contribute to a rolling quota.

After the preserved cooldown expired at 17:17:48 UTC, 26 message requests and 17 public replies received HTTP 200 by 17:21:13 UTC. The queue did make progress, but further message requests returned code 4 as app processing usage reached 103 percent, call_count 20 and CPU 0. Business usage remained at 1. This is an intermittent recovery, not proof of sufficient campaign capacity.

The rejection at 17:21:04 UTC has provider trace AVtMTqsYTdySc73yk90uvXy. A subsequent rejected recovery at 17:22:06 UTC has trace A8bOq2xWVswhS3kmvohkDuq, app total_time 101 and call_count 20. The recovery state correctly retained the app scope and increased the next retry from 60 to 120 seconds. No new 30 minute global pause was created.

At 17:23:16 UTC, the owner authorized a temporary single DM flow for the paid Part 3 Reel, https://www.instagram.com/reel/DhF0tVRI4tG/. The shared URL resolved to this exact permalink. The active rule and 62 queued first messages were changed to send their existing links directly, without a follow check. Existing conversations, uncertain sends, message text, activation dates, public acknowledgement dependencies and all provider retry dates were preserved. This reduces required messages per new participant but cannot increase Meta's quota. The private backup and exact migration evidence are in data/campaign-single-dm-20261218-122230.

At 17:25:51 UTC, one of those converted messages had a saved Meta message ID and its public acknowledgement had a saved reply ID. The other 61 converted messages remained pending. There were 72 pending jobs across the workspace and zero public acknowledgements waiting behind terminal first message failures. Additional code 4 errors continued with app processing usage of 100 to 101 percent. The worker was healthy and automatic queue recovery remained enabled. The requested scheduled observation was completed and paused; delivery processing was not paused.

## What the evidence does not establish

The allocated processing allowance and each request's contribution are not exposed by these percentage headers. App Review is incomplete, but Meta's Instagram documentation does not establish that business verification alone increases this processing allowance. The documented larger standard versus development quota tiers in the general rate limit guide refer to Marketing API access, and cannot be applied to Instagram DMs without evidence.

Manychat states that its Meta Business Partner status does not grant special access or exempt it from Meta's rules. Its actual processing quota allocation is not available to this investigation.

## Request attribution analysis at 17:31 UTC

The read only analysis in data/meta-quota-attribution-20261218-123051/analyze.py combines numeric request telemetry from both connected workspaces. Both inherit the same configured app, and only the owner has a saved Meta configuration. The running process inventory showed one delivery server and one supervisor. No new Meta requests or customer messages were created for this analysis.

The snapshot contains 21,211 recorded requests, including 507 responses with app usage and 19,761 with business usage. For comparable complete one hour windows, 426 app usage observations were analyzed. The preceding hour of app scoped client request duration predicts processing usage with R squared 0.960. The corresponding business scoped duration has R squared 0.0004. This strongly supports DM sending as the source of the current processing exhaustion, rather than accumulated background reads, but remains observational evidence.

The fitted relationship is approximately processing percentage = 1.18 + 0.80 times the preceding hour of app scoped request duration in seconds. It reaches 100 percent at about 123 seconds of client measured duration. This is an empirical client elapsed time equivalent, not a disclosed Meta processing allocation. Network overhead, delayed accounting, rounding and unobserved calls prevent treating it as the actual quota. It explains why requests taking several seconds each can exhaust processing after only a few dozen sends while call count stays low.

A concrete recovery burst contained 24 accepted DM requests before a code 4 rejection. During that burst app processing usage rose from a low of 56 percent to 101 percent. Plain link DMs also encountered the processing limit after the campaign change, so removing button templates alone has not removed this bottleneck.

Meta documents a private reply count limit of 750 calls per hour per professional account for post and Reel comments. Our actual rejection is app error 4, with the app processing counter exhausted and business metrics near 1. The published message count allowance is not a guarantee of processing capacity. The specific support question is why these valid Unified Login sends encounter this small app processing allowance and whether their quota assignment is correct.

Meta's general application call allowance depends on active app users. A larger established app can therefore have a different overall call allowance, but that documentation does not disclose this integration's processing denominator or Manychat's allocation. Manychat also supports Unified Instagram onboarding, so the login family alone is not evidence that our integration is wrong. App Review status is a separate confirmed production readiness gap, not a proven explanation of this processing allocation.

## App Review submission text

For instagram_basic: JustCreate lets a creator connect their professional Instagram account and select their own post or Reel for a comment automation. It reads the connected account identity and media so the creator can configure the correct automation.

For instagram_manage_comments: JustCreate receives comment notifications on the connected account's selected posts, matches the creator's configured keywords, and posts the creator's public acknowledgement only after Meta confirms the opening private reply. It uses bounded comment reads to recover missed notifications.

For instagram_manage_messages: JustCreate sends one private opening reply to an eligible comment. If a creator enables the follow requirement, a recipient interaction starts the follow check and the details are sent only after the relationship is verified. The app processes signed messaging notifications and uses bounded conversation reads to recover missed interactions. It preserves the seven day private reply limit and the original 24 hour response window. Unconfirmed sends are held for review rather than automatically repeated.

## Dashboard work needed

1. Complete the required business verification for portfolio 1708004417667581 using accurate legal details and evidence. The app is published and Tech Provider enrollment is complete.
2. Finish App Review draft 41572604388993256 for the three Instagram permissions and public_profile. The descriptions are saved; the request is not submitted.
3. Provide a stable reviewer URL, an isolated review workspace, and an authentic recording showing account connection, post selection, a keyword comment, the opening DM, public acknowledgement and recipient interaction. Do not provide the owner's live workspace credentials or private data.
4. Finish the applicable review requirements, obtain approval and confirm Live mode for accounts without an app role.
5. Verify the observed quota and actual accepted message throughput afterward. Approval is not evidence that the quota problem is solved.

## Draft request to Meta

I am the developer of JustCreate, an Instagram comment automation app using Unified Login with a valid Business Integration System User token. On December 19 at 08:10:46 UTC, queued message sends returned HTTP 403, error 4, app processing usage 103 percent and call count 17 percent after 35 successful messages in the preceding hour, while business usage remained 1 percent. Could you confirm whether app 41012272621693105 has the correct messaging processing allocation and how we can obtain adequate production capacity?

Attach the numeric quota evidence and the current provider trace AclznWAeomU_gRmJe6XS_Fx. Include the earlier trace identifiers if Meta requests historical examples. Do not attach tokens, passwords, app secrets, message content or customer identifiers. A trace was not retained for the initial historical response; the later traces came from existing authorized queue processing.

## Primary references

1. [Unified Login requirements](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/permissions)
2. [Application permission review status](https://developers.facebook.com/docs/graph-api/reference/application-permission/)
3. [Access levels and business verification](https://developers.facebook.com/documentation/development/graph-api/overview/access-levels)
4. [Instagram App Review](https://developers.facebook.com/documentation/instagram-platform/app-review)
5. [Meta rate limits](https://developers.facebook.com/docs/graph-api/overview/rate-limiting/)
6. [Manychat's explanation of partner status](https://help.manychat.com/en/articles/17741893-is-manychat-a-meta-business-partner)
7. [Manychat's use of Unified Instagram onboarding](https://help.manychat.com/en/articles/17741911-follow-to-dm-on-instagram-say-hi-to-new-followers-beta)

## Earlier support attempt before publication, December 18, 2026

The owner signed in to Facebook on the Mac mini. The authenticated dashboard for Replylane, App ID 41012272621693105, visibly shows Unpublished. The Publish page lists the privacy policy URL requirement and its Publish button is disabled. No app settings were changed. Business verification remains unverified by this investigation.

No support ticket was created. The developer bug form states that direct technical support for Instagram Messaging is unavailable. The Graph API Application category is also unavailable. Both direct developers to the community forum, whose Ask a Question control is disabled in this session. The separate compliance ticket form only offers Data Handling Questions and App Re-review, neither of which accurately describes this request.

The findings summary and request for specialist investigation were sent privately to the Meta AI business assistant. It initially offered escalation, then explicitly stated that it could not escalate to a live agent. The support overview showed no cases and no case number was issued. The evidence attachment was not uploaded and no public forum post was published.

The assistant attributes the quota to Development mode and incomplete Advanced Access review. This is an automated support assertion, not a verified engineering diagnosis. The Unpublished status is independently confirmed in the dashboard, but the exact relationship to the processing allocation still requires confirmation or measured throughput after production setup is completed. Do not promise that publishing alone resolves the quota.

The exact support exchange, screenshots, updated sanitized evidence and unsuccessful submission record are saved in data/meta-support-ticket-20261218-124737.
