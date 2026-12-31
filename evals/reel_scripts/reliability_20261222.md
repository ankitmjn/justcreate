# Live provider reliability check, 22 December 2026

This is a completed short synthetic evaluation, separate from the original creative quality comparison. It exercises OpenAI GPT 6.1 Terra, Claude Sonnet 5.5 and Qwen4 Max with all 30 English and Hinglish briefs in sequential and concurrent rounds. Gemini is not called.

Observation window: 2026-12-22T08:53:30Z through 2026-12-22T09:03:01Z, request start timestamps in UTC. There are 180 saved attempts. The cost ceiling is $3, with conservative reservations for all in flight calls and missing usage. Known estimated usage cost is $0.584910. Missing usage attempts: 0. The Qwen component is an upper estimate at full input rates.

| Provider | Serial valid / 30 | Serial p95 | Concurrent valid / 30 | Concurrent p95 | New generation cost, USD |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Claude Sonnet 5.5 | 30/30 | 5.33s | 30/30 | 5.28s | $0.378662 |
| OpenAI GPT 6.1 Terra | 30/30 | 7.17s | 30/30 | 7.47s | $0.089995 |
| Qwen4 Max | 30/30 | 6.83s | 30/30 | 7.85s | At most $0.116253 |

Concurrent batches have a maximum of three calls in flight to one provider, with providers tested in separate batches. Serial calls use a seeded shuffled order across providers. These are modest load checks, not saturation tests. Repeated prompts may benefit from caching. API request elapsed time includes the complete response and excludes queueing before submission and retry sleeps. Network calls use the existing evaluation adapter, with a 10 second connect timeout and 90 second read timeout; the 30 second target is an observed response criterion, not a hard product deadline.

The project test suite ran during the early sequential phase, so small local host load differences may affect timings. Concurrent rounds ran after it finished. No India server or browser based user journey was exercised. Results should not be presented as production response time guarantees.

A valid result here means an HTTP success, a parseable application script and no mandatory rule issue. It does not mean factually approved or publishable. First attempts, any retries and unknown failed usage remain separate in summary.json. No output has been approved or shared.

Predeclared short test gates: at least 98% valid first attempts, 100% eventually valid jobs, at least 98% valid first responses within 30 seconds and successful response p95 at most 15 seconds. The pass result is a pilot screening criterion, not a statistically demonstrated SLA. The 95% upper failure bound after zero failures in 60 trials is approximately 4.87% under an ideal independent stationary model.

The offline routing tests inject primary 503, 429 and timeout failures, verify one bounded transient retry, and then exercise fallback. Authentication and validation failures go directly to fallback. Long Retry After skips a primary retry. Both providers failing returns no script. Input preservation, unapproved status and the absence of unnecessary fallback on primary success are checked. These tests are deterministic simulations of the evaluation harness, not claims that production failover is implemented.

The harness also tests budget accounting with concurrent calls, saving failed attempts, skipping completed work on resume, and stopping repeated service errors for one provider while allowing others to continue. Focused evaluation tests passed 32/32. The full repository suite passed 2,140 tests.

Artifacts: [manifest](../../data/reel_comparison/20261222_reliability/manifest.json), [attempts](../../data/reel_comparison/20261222_reliability/attempts.jsonl), and [summary](../../data/reel_comparison/20261222_reliability/summary.json). The manifest fixes the prompt, model IDs, pricing, request settings, load pattern and gates before requests.

A later observation window can use the same command with a new dated output folder. Resuming this folder does not repeat completed jobs. Running across additional days and from the actual deployment region is needed for stronger operational confidence. No future run has been scheduled.

```sh
.venv-live/bin/python scripts/reel_reliability.py --run --out data/reel_comparison/20261222_reliability
```
