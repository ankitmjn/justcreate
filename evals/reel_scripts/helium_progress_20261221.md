# Gemini Helium historical progress, closed 22 December 2026

Closed by user decision: Gemini is excluded from launch. No further Gemini recovery should run. The complete three provider launch comparison is in [the launch report](launch_comparison_20261221.md). The record below describes the state at closure.

The historical four provider comparison remains incomplete: 108 valid scripts out of 120. The latest user requested retry made seven Gemini requests, recovered JC14_hinglish and returned six HTTP 503 service errors. Gemini now has 18 valid scripts, nine English and nine Hinglish, with 12 still pending. No launch provider has been selected or configured.

The earlier scheduled recovery made six requests after the daily reset, all HTTP 503. Together, today's attempts total 13 requests, leaving seven within the evaluation guard of 20 per Pacific calendar day. The latest batch included a cooldown of more than one minute and at least 15 seconds between request starts. Five consecutive service errors followed the one success, including two after the cooldown. Further calls were stopped because service errors persisted. Google did not report a new daily quota error in this retry. Even if every remaining allowed request succeeded, seven requests would not finish the 12 missing scripts today.

Across the complete Helium history there are 30 primary attempts and 13 recovery attempts. Seventeen scripts succeeded initially and one recovered. The failures comprise 19 HTTP 503 responses and six earlier HTTP 429 responses. All attempts are preserved. Failed calls did not return token usage, so their cost remains unknown, not zero. The original Hydrogen failures remain in data/reel_comparison/20261221_launch. All 90 OpenAI, Claude and Qwen attempt records are unchanged.

All 18 complete groups have been assessed by both existing blinded evaluators with all four scripts present, yielding 144 valid individual assessments. The new group was checked against its brief, with evidence and evaluator disagreements added to spot_audit.json. These are AI assessments and a Codex spot audit, not human creator judgments. Actual editing time is unmeasured. Incomplete groups remain outside this assessment pass.

The report and comparison artifacts now describe this matched 18 brief subset explicitly. It must not be treated as the full 30 brief comparison or compared directly with the previous 30 brief scores. See [the current comparison](launch_comparison_20261221.md), [the README](README.md) and data/reel_comparison/20261221_helium/resume_plan.json.

Recovery pass 1 has attempted all 13 originally missing briefs. If the user explicitly reopens Gemini testing, a later retry would need recovery pass 2 and the daily request guard, including failed calls. Current authorization to resume is closed. Do not enable billing or change the model. The saved resume plan includes the command and guard requirements. The original one time automation has already ended; no new automation was created.

No application code changed during this retry. The previous full test suite passed 2,127 tests. Artifact checks confirm consistent counts, preserved original outputs and blank human timing fields. Production settings and review and approval before sharing remain unchanged.
