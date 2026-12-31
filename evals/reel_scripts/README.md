# Reel script provider comparison

This pack compares OpenAI, Claude, Gemini and hosted Qwen. The first live run is saved under `data/reel_comparison/20261221_launch/`. See `launch_comparison_20261221.md` for its results and limitations. Provider credentials belong only in the ignored local `.env` file. The production provider and creator approval flow are unchanged.

## Briefs

`briefs.json` contains 30 synthetic briefs: 15 concepts, each requested in English and Roman Hinglish. Each language has three concepts in each category: beauty, fashion, food, travel and product demonstrations. Durations span 15, 30, 45 and 60 seconds. All brands, product facts and offers are fictional evaluation fixtures, even if a similar name exists in the market.

The two versions of each concept share identical facts, constraints and creator direction. Only the language field differs. The instructions are written in English for both versions to isolate the quality of the requested output language. This first comparison does not measure understanding of Hindi or Hinglish input briefs.

Before running, a human should review and freeze the corpus. These synthetic fixtures do not constitute reviewed real deals or trigger any sharing approval. The dated offer is deliberately fixed for reproducibility; update it and the corpus version before a later evaluation if it becomes stale.

## Run protocol

1. Verify generation access for one current model per provider. Record the exact model identifier, region, API, settings, pricing source and verification date. Listing models proves authentication, not generation quota or paid access. Keep local Qwen as an optional separate baseline, never substitute it for hosted Qwen without labelling that change.
2. Freeze the existing `SCRIPT_SYSTEM` prompt from `replylane/qwen_worker.py`. Send each provider the same prompt and the output of `creative_input(brief, brand)`. Do not send evaluation identifiers, private deal notes, financial records or reviewer scores. Record the prompt and corpus versions alongside results.
3. Make one generation per brief per provider, 120 planned generations. Shuffle provider order within each brief with a recorded seed and use concurrency one for a comparable latency sample. Keep output limits sufficient for the same script format. Record any provider specific settings and reasoning defaults instead of assuming equal numeric temperature values have equal effects.
4. Measure elapsed time from sending each request until the complete response is available. Validate raw text through the existing `model_output` parser and record `review_checks` warnings. Never replace failed generations with the deterministic starter. Keep invalid output and failures visible in the results.
5. Record actual input, output, cached and reasoning token usage where the API provides them. Record missing usage as unknown. Calculate estimated API cost using the verified billing categories and price schedule; report the currency and any conversion rate explicitly. Free credits do not make a provider's normal price zero.
6. Keep the primary sample as the first attempt. A separately labelled recovery pass may retry transient failures, but include all attempts, latency and charges in operational totals. Record rate limits and quota failures separately from content errors. Do not silently remove failures from quality or reliability reporting.
7. Save raw responses and the provider identity mapping under ignored `data/reel_comparison/`. Produce reviewer packets with random candidate identifiers, identical formatting and no provider names, model identifiers, token counts or latency. Do not store credentials, request headers or unfiltered provider exceptions in artifacts.
8. Obtain human scores before revealing provider identities. No script is sent to a brand or published by the comparison. Any chosen script still needs the normal creator review and approval flow in the product.

## Human review

Use at least two reviewers comfortable with Indian creator content and conversational Hinglish. Each reviewer scores candidates independently before discussing disagreements. Randomise candidate order for each brief and balance which provider is seen first. Track reviewer identity with a nonidentifying code.

First check factual correctness and the requested constraints. Record invented benefits, unsupported testimonials, altered prices or codes, missing mandatory wording, disclosure omissions and language or schema failures separately. A candidate with an uncorrected critical factual or instruction failure cannot be classified as ready to use, even if its writing is attractive. Existing automated checks are cues, not evidence that every claim is correct.

Then score each dimension from 1 to 5:

1. Natural language: Would an Indian creator comfortably say these lines aloud? For Hinglish, assess natural switching, Roman spelling and avoidance of literal translation.
2. Hook and flow: Does the opening create interest and lead naturally into the product and CTA without exaggeration?
3. Creator fit: Does the voice follow the supplied style and audience rather than sounding like generic advertising?
4. Filming practicality: Can one creator film the scenes with the stated props, locations and footage?
5. Timing and completeness: Can the spoken script fit the requested duration at a natural pace while covering the brief?

A score of 1 needs a rewrite, 3 is usable after noticeable edits, and 5 needs little or no editing. Preserve the dimension scores. An equal weighted average is a descriptive summary, not a substitute for the critical checks.

For editing effort, start a timer when the reviewer first opens a candidate and stop when the script is ready for creator approval. Include reading, fact checking, edits and a spoken timing check. Pause interruptions and record them separately. Keep the original and edited text, substantive edit count, total active seconds and whether the reviewer abandoned it. If a reviewer stops after a chosen time cap, record the cap and abandonment rather than treating it as a successful completion. Use the same cap for all candidates.

`review_template.json` is a blank record for one reviewer and one blinded candidate. Null values mean unreviewed. Neither a model grade nor a text difference is a measurement of human editing time.

## Decision report

Report English and Hinglish separately and show results for the matched concepts. Include usable first attempt rate, critical failure counts, quality dimension distributions, median active editing time, abandonment rate, median and p90 request latency, estimated cost per attempt, and estimated total API cost per accepted script. Include failures and recovery charges in the cost numerator and completed usable scripts in the denominator. If no scripts are accepted, cost per accepted script is undefined.

This is a small exploratory sample: each provider has 30 outputs but only 15 distinct concepts. Do not treat all 30 as independent concepts or draw a confident category ranking from three pairs. Review systematic failures and run a second sample on the leading candidates before committing to a launch provider. Prefer a provider that meets the agreed quality and factual requirements at an acceptable combination of editing effort, reliability, speed and cost. Agree those requirements before unblinding the results.

## Current launch scope

Gemini is excluded from launch by user decision on 22 December. Its partial results and failures remain preserved for historical reference. Gemini recovery is closed; do not run its saved recovery command unless the user explicitly reopens that work.

The launch comparison uses all 30 briefs for OpenAI, Claude and Qwen: 90 original scripts and 180 blinded AI assessments. The derived artifacts are in data/reel_comparison/20261222_launch_shortlist, with source checksums in provenance.json. Scripts, candidate identifiers and original grades are preserved. Human creator scores and active editing times remain unmeasured. The [launch comparison](launch_comparison_20261221.md) records the primary and fallback recommendation and its limitations.

## Reliability protocol

The separate reliability harness repeats all 30 briefs for each launch candidate in a sequential round and a round with up to three requests in flight to the same provider. That is 180 planned first attempts. Every attempt is saved, retries are separately counted, and only transient transport or service errors allow one retry. Three consecutive transient failures pause a provider. A $3 cost ceiling reserves outstanding calls and failed calls without usage conservatively.

The short test gates are frozen in the manifest before requests: at least 98% valid first attempts, 100% eventual valid jobs, at least 98% valid first responses within 30 seconds and successful p95 response time at most 15 seconds. Passing this small test does not establish an uptime SLA or replace observation across days and the actual deployment region.

```sh
.venv-live/bin/python scripts/reel_reliability.py --run --out data/reel_comparison/20261222_reliability
.venv-live/bin/python scripts/reel_reliability.py --out data/reel_comparison/20261222_reliability
```

The first command makes live generation requests with existing local credentials. It resumes unfinished jobs without repeating completed requests. Use a new dated folder for a genuinely new observation window. The second command only regenerates the summary. [Reliability results](reliability_20261222.md) distinguish live observations, simulated routing faults and remaining limitations.

The routing function in scripts/reel_reliability.py remains an evaluation harness. The application now has its own production scripting route in replylane/script_ai.py, integrated into the existing reviewed brief and approval workflow. Its offline tests cover retry limits, fallback, validation failure, authentication failure, long server cooldowns and both providers failing. It preserves the brief and keeps returned drafts unapproved. The evaluation itself did not change routing. The later implementation routes scripting through Claude and OpenAI while preserving creator approval behavior.

## Human assessment and historical runs

Use the blinded packet and human_review.csv in the launch shortlist folder for creator assessment. Do not fill human timing cells from model estimates. The original data/reel_comparison/20261221_launch folder and later Helium folder remain historical records. The launch shortlist is a derived subset with all 30 briefs for each included provider; it does not blend the original 30 brief scores with the later partial four provider review.
