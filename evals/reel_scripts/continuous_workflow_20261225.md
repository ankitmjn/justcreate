# Continuous script workflow, 25 December 2026

The main creator flow now uses one editable spoken script and conversational revisions. Shot directions are an optional step after saving the script. Existing immutable scene based versions remain readable in their original format and convert only in the working editor. Saving the converted draft creates a new version requiring approval.

## Implemented behavior

1. AI drafting returns continuous prose, caption and sponsorship disclosure. No scene count, scene timing or shot plan is requested.
2. The editor supports direct writing, word count, approximate speaking time, feedback and optional exact passages to preserve. Revision suggestions show the full proposed script and a short edit summary before the creator applies them.
3. Saving persists the script and the latest 20 applied revision exchanges in encrypted version storage. The conversation is excluded from sharing previews and exports. Discarded suggestions do not replace saved work.
4. Optional shot notes open after a version has been saved for the current brief. They contain filming directions and optional on screen text, with no separate dialogue fields. Script revisions preserve existing shot notes. Any saved content change requires another approval.
5. Required wording and disclosure checks, agreement and brief concurrency checks, explicit preview and approval, immutable history and export gates remain in place. Legacy API consumers can still use the older scene format; the creator UI explicitly requests continuous drafts.
6. Claude remains the primary scripting provider and OpenAI the fallback, with the existing bounded retry and failure handling. No message is sent by scripting or export.

## Verification

Full suite: 2243 passed in 109.04 seconds. This includes 28 new tests for continuous generation, legacy history preservation, private conversation storage, bounded input, exact wording, unsupported numeric revisions, stale requests and approval after each kind of edit.

An isolated browser test used a fictional Hinglish coffee campaign. It generated a continuous script, requested a shorter revision while preserving the opening, applied the preview, edited the text directly and saved four immutable versions. It verified an unchecked approval was rejected, approved a script without shot notes, added a shot note, verified the new version could not export without fresh approval, then reviewed and approved it. Reload preserved the script and revision conversation. The sharing preview and approved export excluded the conversation. No outbound message was sent.

The initial AI draft had 159 spoken words against a 45 second target. The editor flagged its estimated length. A conversational revision reduced it to 98 words, and a manual edit brought it to 100. Speaking time remains an estimate and requires a read aloud. Schema checks do not verify every product claim, personal endorsement or numeric association.

A separate isolated assistant test injected two primary timeouts and made a real OpenAI fallback request using the new continuous prompt. OpenAI returned a valid script in 4869 ms. No failure was injected into the production application.

The live pilot was restarted after the full suite passed. Its database and worker health checks passed, the public URL and tunnel were preserved, the updated JavaScript and stylesheet were verified, and an unsaved continuous starter request confirmed the new route without changing the existing demo deal.

The local privacy copy and generated public site bundle describe stored revision conversations. The Railway public site bundle was regenerated locally, not deployed in this task.

## Evidence

1. [Validation](../../data/reel_comparison/continuous_validation_20261225.json)
2. [Restart verification](../../data/reel_comparison/continuous_restart_20261225.json)
3. [Browser screenshot](../../data/reel_comparison/continuous_editor_20261225.jpg)
