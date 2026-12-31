# Human Agent review preparation

Status: application materials prepared locally. Meta approval and business verification have not been checked because the connected browser is not signed in. Nothing has been submitted. The live seven day feature remains disabled.

## Request description

JustCreate provides a custom inbox where an Instagram professional account owner manually reads and responds to incoming enquiries. Some enquiries require checking availability, a location, or missing information with the sender. The owner may be working on a shoot or away over a weekend and cannot always resolve the enquiry within 24 hours. We request Human Agent access so a person can continue that unresolved, user initiated conversation from the inbox within seven days of the sender's latest message.

Each extended window reply is composed by the person in the inbox, saved, previewed with its recipient, and explicitly approved before sending. The extended window does not offer generated reply suggestions. Unchanged generated drafts are rejected. The server attaches HUMAN_AGENT only to eligible manual sends, and checks the latest incoming message and approval configuration again at send time. There are no automated follow ups, scheduled sends, bulk sends, or unsolicited promotional messages in this path. Sending stops after seven days unless the sender starts a new eligible window.

## Demonstration script

1. Use the same Meta app submitted for review and a dedicated review workspace with synthetic data. Never give reviewers access to the creator's existing financial records, messages, saved tokens, or live workspace password.
2. Sign into the review workspace and show Instagram connection through Facebook Login for Business. Reviewers must be able to connect their own professional account.
3. Initiate an enquiry from a separate Instagram account and show it arriving in Brand deals. Open the conversation and show the received message and timestamp.
4. Show a real unresolved conversation older than 24 hours and younger than seven days, using only access allowed for the app's current review or test status. Do not edit timestamps in live records to manufacture eligibility.
5. Show the manual reply editor and the deadline notice. Write a response addressing the sender's question, select the manual response confirmation, and choose Preview reply.
6. Show the recipient and exact message, then choose Approve and send. Verify receipt on the sending Instagram account. Use only dedicated test participants who have agreed to the demonstration.
7. Show that a conversation older than seven days has sending disabled, and that an unchanged generated draft cannot be used as a Human Agent reply.
8. If instagram_manage_messages is also being requested, include the broader inbox, connection, deletion, and unsent message demonstration that Meta requests. The current unsent webhook handling needs further work before claiming this requirement is met.

Local sandbox tests simulate sends and cannot substitute for a real Meta delivery recording. A real recording has not yet been made.

## Before submission

1. Inspect App Review for the exact app, including Human Agent and instagram_manage_messages access, prior requests, and any business verification requirements. Do not infer approval from an access token or a connected Instagram account.
2. Resolve the dashboard's actual prerequisites. Confirm the operator's legal business details with the owner if verification requires them.
3. Provide a stable reviewer URL and dedicated review credentials. The current temporary Cloudflare pilot URL and single private workspace are not a finished reviewer environment.
4. Update the public privacy and deletion information to match actual inbox processing and provide the operator's contact details. The existing pages describe a private household pilot. Do not invent legal or contact information.
5. Finish applicable message deletion and unsent message processing before recording a full inbox review.
6. Record the implemented flow, attach the description and reviewer instructions, and review the final request. Do not state that a sandbox demonstration proves live delivery.
7. After Meta approval is visibly verified, set META_HUMAN_AGENT_APPROVED_APP_ID to the exact approved app ID in the application runtime and restart it. Keep it empty until then. Approval for one app must never enable another app.

## Implementation and validation

Settings binds activation to the approved app ID. BrandService calculates the 24 hour and seven day windows with a 30 second safety margin, validates manual composition, binds preview tokens to the send mode, and checks eligibility again while claiming the send. MetaClient allows only HUMAN_AGENT on direct recipient messages when configured approval matches. Automated comment and DM share flows retain their standard sending behavior.

The live pilot supervisor builds a restricted environment. An approved setting will need to be added to its deployment configuration or the local .env after dashboard verification. Do not merely change a shell environment and assume the supervised process inherited it.

## Official references

1. [Meta Human Agent feature](https://developers.facebook.com/documentation/development/features-reference/human-agent)
2. [Instagram review for apps used by other businesses](https://developers.facebook.com/documentation/business-messaging/instagram-messaging/app-review/apps-for-other-businesses)
3. [Human agent escalation](https://developers.facebook.com/documentation/business-messaging/instagram-messaging/features/human-agent-escalation)
4. [Send API message tags](https://developers.facebook.com/docs/graph-api/reference/page/messages/)
