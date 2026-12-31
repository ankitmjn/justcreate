# Creator workflow learned from the shared campaign conversation

Source: [District Social Campaign Ideas](https://chatgpt.com/share/6b2e6246-16d4-83ec-8662-db82315ab9cd), reviewed on 25 December 2026. The campaign offers below describe that historical brief, not verified current offers.

The creator pasted the campaign message first. The initial answer followed the campaign's distribution suggestions, then misread a correction as a request for street interviews. She clarified that she would film alone at home and supplied her own story: being the friend who plans everyone's outings.

She then shortened the draft, explored stronger hooks, returned to an earlier opening, removed the shopping offer, refined the brand transition, shaped a playful ending and cut one redundant example. The creator supplied direction and language throughout. The useful output came from iterative collaboration, not a single generation.

Some rough feedback changed the offer amounts. The original brief and final script agreed on 2000 for dining, 500 for movies and a minimum of 200 for events. This motivates keeping reviewed campaign facts separate from creative revision instructions. Her personal endorsement language was supplied by her, not permission to invent endorsements for other creators.

## Implemented product flow

1. Paste the original campaign brief and request suggested details. Review a preview before applying the suggestions to the form. Missing information is surfaced as questions. Extracted facts and mandatory wording must be verbatim source quotations.
2. Review campaign facts, optional points, mandatory wording, language, duration and call to action. Source text is retained with the encrypted brief revision.
3. Add the creator's own story, filming setup, angle and preferred opening. The campaign's channel strategy does not determine the filming format.
4. Request three angle and hook options, or enter an angle manually. Choosing an option changes the editable brief and requires review and saving.
5. Draft with the existing Claude primary and OpenAI fallback. Read the complete spoken script alongside editable scenes.
6. Request a revision in natural language, for the whole script, hook, ending or one scene. Lock scenes that must remain unchanged. Preview a suggestion before applying it as an unsaved draft.
7. Save a new version, review the exact script and explicitly approve it before preparing a sharing copy. No action sends or publishes content.

## Boundaries

Only pasted text is supported for campaign intake in this slice. Document upload and voice transcription are not implemented. Creators can paste extracted text or their own dictation. There is one Reel per confirmed deal.

Extraction sends only the source text explicitly submitted for extraction. Concept and drafting requests use reviewed creative fields and exclude that original text. Revisions also send the current draft and feedback. The route, request limits, model refusal behavior and sanitized logging remain the same.

Source quoting, mandatory wording, numeric checks and server enforced scene locks are editing safeguards. They do not verify every claim, amount to category association, personal endorsement, offer validity or real speaking time. Human review remains necessary. Subtle integration retains disclosure.

Suggestions do not write database state. Explicit brief and version saves retain immutable history. Concurrent changes reject late suggestions. Provider failure leaves the current editor and saved work intact.

## Verification

The isolated browser walkthrough used a fictional weekend planning campaign and real hosted AI requests. It covered extraction preview, brief review, a solo home filming preference, three creative options, selecting and reviewing an angle, Hinglish generation, locking the opening scene, previewing and applying a revision, saving version 2 and explicit sharing approval. API checks confirmed that the preview did not save anything, the locked opening and scene durations were identical, the selected hook was used, and no messages were sent.

The existing production routing remains Claude primary with OpenAI fallback. The test server was stopped after verification. The shared real conversation was used for analysis, not imported into a live campaign or sent to another model.

[Validation record](../../data/reel_comparison/workflow_validation_20261225.json)

[Revision preview screenshot](../../data/reel_comparison/workflow_revision_preview_20261225.jpg)

The final full suite passed with 2215 tests in 110.99 seconds. The focused scripting and workflow suite passed with 137 tests.

The live pilot was restarted after validation. Health checks, current frontend assets and authenticated workflow endpoints passed. The existing demo deal stayed unchanged, and the public URL and tunnel were preserved. [Restart record](../../data/reel_comparison/workflow_restart_20261225.json).
