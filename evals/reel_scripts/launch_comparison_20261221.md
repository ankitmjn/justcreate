# JustCreate launch provider comparison, 22 December 2026

Implementation follow up: Claude primary and OpenAI fallback are now wired into the application scripting endpoint with bounded retries, request deadlines and mandatory validation. Live synthetic checks passed for both the primary and an injected primary outage with a live fallback. Review and approval before sharing remain required. The comparison below records the earlier evaluation decision; its references to unchanged routing describe that evaluation, before implementation.

Recommendation: Claude primary, OpenAI fallback. Gemini is excluded from launch by the user decision. This report compares all 30 original briefs for OpenAI, Claude and Qwen, with 90 saved scripts and 180 blinded machine assessments. The additional live reliability test is complete. Production routing has not changed.

Claude is the primary candidate because its original scripts needed fewer estimated substantive edits and had the strongest overall AI quality score. OpenAI is the fallback candidate because it passed the same reliability checks, has the lowest estimated generation cost, and had fewer confirmed claim or resource problems than Qwen in the original spot audit. Qwen is a reserve candidate: its Hinglish score is effectively tied with Claude, and reliability results should be assessed independently of the content concerns.

| Provider | English quality / 5 | Hinglish quality / 5 | Overall / 5 | Moderate edits / 30 | Original median response | Estimated USD / 1,000 drafts |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Claude Sonnet 5.5 | 4.53 | 4.43 | 4.48 | 4 | 3.65s | $6.29 |
| OpenAI GPT 6.1 Terra | 4.21 | 4.31 | 4.26 | 13 | 4.18s | $1.53 |
| Qwen4 Max | 4.35 | 4.43 | 4.39 | 8 | 5.56s | At most $1.96 |

All three completed 30/30 original first attempts with no invalid schema or missing mandatory wording. Quality scores are averages from two AI evaluators, not human creator judgments. Editing bands use the heavier of the two evaluator estimates. Actual human editing time remains unmeasured. OpenAI had 1 none, 16 light and 13 moderate classifications; Claude had 26 light and 4 moderate; Qwen had 22 light and 8 moderate. No heavy band was assigned.

Claude’s apparent quality lead is not conclusive. OpenAI judged its own scripts 4.76 and Claude scripts 4.75, effectively tied; Claude judged its own scripts 4.21 and OpenAI 3.75. Both judges are competing models. Qwen and Claude Hinglish scores differ by less than 0.01 before rounding. We should treat the pairing as an evidence informed pilot recommendation rather than a proven human quality ranking.

The original spot audit found a Qwen dosage assertion not present in the brief, invented hill scenery that the brief prohibited, and a measuring tape outside the allowed props. OpenAI had a one kurta styling mismatch and some procedural or repetitive voiceover. Claude had no critical flags in the original machine pass, which does not establish that every claim was correct; a later audit of a retained phone stand script found unnecessary laptop and notebook props. All providers still require factual checks against the reviewed deal brief.

The new reliability run repeated the complete 30 brief corpus twice per provider: one sequential round and one round with up to three simultaneous requests to the same provider. That adds 60 requests per provider, 180 planned requests. The pass criteria were recorded in the run manifest before calls: at least 98% valid first attempts, all jobs eventually valid, at least 98% valid responses within 30 seconds, and successful response p95 no higher than 15 seconds. Only transient failures permit one separately logged recovery attempt.

| Provider | New first attempt valid | Eventually valid | Retry requests | Median / p95 response | Short test gate |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Claude Sonnet 5.5 | 60/60 | 60/60 | 0 | 3.78s / 5.28s | Passed |
| OpenAI GPT 6.1 Terra | 60/60 | 60/60 | 0 | 5.02s / 7.20s | Passed |
| Qwen4 Max | 60/60 | 60/60 | 0 | 5.23s / 7.61s | Passed |

These results describe a short test from this Mac and account configuration. They do not establish 99.9% uptime, Indian deployment latency, sustained production capacity or resilience across multiple days. Even zero failures in 60 trials leaves a one sided 95% upper failure bound of about 4.87% under an independent stationary trial assumption; this repeated same session sample may be correlated. The earlier 30 original successes per provider are separate supporting observations, not an uptime guarantee.

The evaluation routing harness passed offline fault drills for service failure, rate limiting, timeout, authentication failure, invalid schema, missing mandatory wording, long Retry After and failure of both providers. It preserves the same input, tries at most two primary requests for transient failures and one fallback request, and keeps any output unapproved. A total failure returns an explicit failure with no invented draft. These drills are simulated and are not live provider outage observations. The harness is not integrated into the product yet.

For implementation, use Claude first and OpenAI as the fallback, with explicit response deadlines, bounded retries, failure monitoring and the same strict validation. Keep the reviewed deal brief and creator edits intact, and require creator review and approval for every generated or fallback script. No credentials, billing, production provider or approval flow was changed during the comparison.

At the original observed token usage, Claude costs roughly $4.76 more than OpenAI per 1,000 drafts. This difference is small enough for editing effort to matter economically, but no measured editing saving has been established. Qwen is conservatively priced with all input charged at the standard rate because its model specific cache discount is not verified. Normal rate estimates exclude credits, tax and currency conversion.

Pricing sources checked for the existing model IDs: [OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-6.1-terra), [Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing), and [Qwen4 Max pricing](https://www.alibabacloud.com/help/en/model-studio/qwen4-max). The frozen run manifest retains the exact rates and request settings used in the estimates.

The corpus has 15 synthetic concepts, each requested in English and Roman Hinglish, across five categories. The input brief is English in both cases. This is not a test of Hinglish input understanding, 30 independent concepts or actual customer deals. Provider prompts and output limits are identical, but practical reasoning settings differ: OpenAI none, Claude adaptive low effort and Qwen thinking off. New reliability outputs are validated for format and mandatory rules; their creative quality has not been given a new human or AI score.

The complete launch shortlist artifacts are in [the shortlist folder](../../data/reel_comparison/20261222_launch_shortlist): comparison.csv, quality_summary.json, attempts.jsonl, machine_reviews_unblinded.json, spot_audit.json, blind_review.md, human_review.csv, decision.json and provenance.json. All original scripts and reviews were reused without regeneration or score changes. Historical Gemini attempts remain in their original folders; recovery has been closed and no further Gemini requests were made.

See [the reliability results](reliability_20261222.md) and [the evaluation README](README.md) for scope and reproduction. The full test suite passed 2,140 tests. Human review fields are blank, and approval before sharing is unchanged.
