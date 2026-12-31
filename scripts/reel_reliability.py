"""Explicit synthetic reliability evaluation. Never changes application routing or shares drafts."""
import argparse
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import math
from pathlib import Path
import random
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import reel_compare as compare

PROVIDERS = ('openai', 'claude', 'qwen')
PHASES = {'serial': 1, 'concurrent': 3}
TARGET_SECONDS = 30
BUDGET_USD = 3.0


def accepted(result):
    assessment = result.get('assessment') or {}
    return bool(result.get('success') and assessment.get('schema_valid') and not assessment.get('issues'))


def retryable(result):
    return (result.get('http_status') == 429 or result.get('http_status', 0) >= 500
            or result.get('error') in ('timeout', 'network_error'))


def reserve(provider, prompt):
    rates = compare.PROVIDERS[provider]
    return ((len((compare.SCRIPT_SYSTEM + prompt).encode()) + 512) * rates['input'] * 1.25
            + compare.MAX_TOKENS * rates['output']) / 1e6


def perform(provider, keys, row):
    prompt = compare.canonical(compare.creative_input(row['brief'], row['brand']))
    result = compare.call(provider, keys, compare.SCRIPT_SYSTEM, prompt)
    if result.get('success'):
        result['assessment'] = compare.assess(result['raw_text'], row['brief'])
    return result


def route_draft(row, invoke, sleep=time.sleep):
    """Evaluation harness policy, not a production integration.

    One transient primary retry, then one fallback attempt. Validation failures
    go directly to fallback. Every output remains unapproved.
    """
    attempts = []
    for provider, count in (('claude', 2), ('openai', 1)):
        for index in range(count):
            result = invoke(provider, row)
            attempts.append(result)
            if accepted(result):
                return dict(status='draft', selected_provider=provider, approved=False,
                            requires_review=True, attempts=attempts,
                            script=result['assessment']['script'])
            if not retryable(result) or index + 1 == count:
                break
            # Long server cooldowns should trigger fallback, not a shorter retry.
            delay = max(2, result.get('retry_after_seconds', 0))
            if delay > 10:
                break
            sleep(delay)
    return dict(status='generation_failed', selected_provider=None, approved=False,
                requires_review=True, attempts=attempts, script=None)


def manifest_for(rows):
    config = dict(corpus=rows, providers={p: compare.PROVIDERS[p] for p in PROVIDERS},
                  requests={p: compare.request_spec(p, 'SYSTEM', 'PROMPT') for p in PROVIDERS},
                  prompt=compare.SCRIPT_SYSTEM, phases=PHASES, max_output_tokens=compare.MAX_TOKENS,
                  seed=20261222, budget_ceiling_usd=BUDGET_USD, success_target_seconds=TARGET_SECONDS,
                  retry_policy='One separately recorded retry for transport, 429 or 5xx failure',
                  gates=dict(first_attempt_valid_fraction=.98, eventual_valid_fraction=1.0,
                             successful_p95_seconds=15, first_attempt_within_30_fraction=.98),
                  limits=['Short same session sample, not an uptime SLA or multi day soak',
                          'Synthetic repeated prompts can benefit from cache',
                          'Mac host network route, not India deployment latency',
                          'Schema and mandatory checks do not prove factual correctness'],
                  human_editing_seconds=None, production_routing_changed=False)
    return dict(config, fingerprint=compare.digest(compare.canonical(config)))


def load(folder):
    return compare.load_results(folder)


def run_phase(folder, phase, rows, keys, ceiling=BUDGET_USD):
    previous = load(folder)
    paused = set()
    rng = random.Random(20261222)
    # Concurrent batches exercise each provider with up to three requests in flight.
    batches = [[(p, row) for row in rows] for p in PROVIDERS] if phase == 'concurrent' else [
        [(p, row) for row in rows for p in PROVIDERS]]
    for batch in batches:
        rng.shuffle(batch)
        jobs = []
        for provider, row in batch:
            job_id = f"{phase}:{provider}:{row['id']}"
            related = [r for r in previous if r['job_id'] == job_id]
            if not related:
                jobs.append((provider, row, job_id, 1))
            elif len(related) == 1 and not accepted(related[0]) and retryable(related[0]):
                jobs.append((provider, row, job_id, 2))
        pending = {}
        with ThreadPoolExecutor(max_workers=PHASES[phase]) as pool:
            while jobs or pending:
                while jobs and len(pending) < PHASES[phase]:
                    provider, row, job_id, attempt = jobs[0]
                    prompt = compare.canonical(compare.creative_input(row['brief'], row['brand']))
                    reservation = reserve(provider, prompt)
                    if compare.cost_used(previous) + sum(x[4] for x in pending.values()) + reservation > ceiling:
                        if pending:
                            break
                        raise ValueError('Evaluation cost ceiling reached; saved attempts preserved.')
                    jobs.pop(0)
                    if attempt == 2:
                        first = next(r for r in previous if r['job_id'] == job_id)
                        time.sleep(max(2, first.get('retry_after_seconds', 0)))
                    future = pool.submit(perform, provider, keys, row)
                    pending[future] = (provider, row, job_id, attempt, reservation)
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    provider, row, job_id, attempt, reservation = pending.pop(future)
                    result = future.result()
                    result.update(job_id=job_id, brief_id=row['id'], language=row['brief']['language'],
                                  phase=phase, attempt=attempt, reserved_usd=reservation,
                                  approved=False, requires_review=True)
                    compare.append_result(folder, result)
                    previous.append(result)
                    print(json.dumps(dict(phase=phase, provider=provider, brief=row['id'], attempt=attempt,
                                          valid=accepted(result), status=result.get('http_status'),
                                          seconds=result['elapsed_seconds'], completed=len(previous))), flush=True)
                    if provider not in paused and attempt == 1 and not accepted(result) and retryable(result):
                        jobs.append((provider, row, job_id, 2))
                    recent = [r for r in previous if r['provider'] == provider and r['phase'] == phase][-3:]
                    if len(recent) == 3 and all(not accepted(r) and retryable(r) for r in recent):
                        # Drain in flight work, but avoid a storm against an unavailable provider.
                        jobs = [j for j in jobs if j[0] != provider]
                        paused.add(provider)
                        print(json.dumps(dict(paused_provider=provider, reason='Three consecutive transient failures')), flush=True)
    return summarize(folder)


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values)*fraction)-1] if values else None


def summarize(folder):
    attempts = load(folder)
    metrics = {}
    for provider in PROVIDERS:
        rows = [r for r in attempts if r['provider'] == provider]
        first = [r for r in rows if r['attempt'] == 1]
        good = [r for r in first if accepted(r)]
        completed = {r['job_id'] for r in rows if accepted(r)}
        times = [r['elapsed_seconds'] for r in good]
        within = sum(r['elapsed_seconds'] <= TARGET_SECONDS for r in good)
        metrics[provider] = dict(planned_first_attempts=60, first_attempts=len(first),
            first_attempt_valid=len(good), eventual_valid=len(completed), retry_requests=len(rows)-len(first),
            first_attempt_within_30_seconds=within, successful_median_seconds=statistics.median(times) if times else None,
            successful_p95_seconds=percentile(times, .95),
            http_failures=dict(Counter(str(r.get('http_status')) for r in rows if not r.get('success'))),
            validation_failures=sum(bool(r.get('success')) and not accepted(r) for r in rows),
            estimated_usd_known=round(sum((r.get('tokens') or {}).get('estimated_usd', 0) for r in rows), 6),
            usage_missing_attempts=sum(not r.get('tokens') for r in rows),
            total_request_seconds=round(sum(r['elapsed_seconds'] for r in rows), 4),
            one_sided_95_failure_upper_if_zero=(1-.05**(1/len(first))) if first and len(good)==len(first) else None,
            phases={phase: dict(attempts=sum(r['phase']==phase for r in first),
                                valid=sum(r['phase']==phase for r in good),
                                successful_p95_seconds=percentile([r['elapsed_seconds'] for r in good if r['phase']==phase], .95))
                    for phase in PHASES})
        metrics[provider]['short_test_gate_passed'] = (len(first)==60 and len(good)/60 >= .98
            and len(completed)==60 and within/60 >= .98 and percentile(times,.95) <= 15)
    (folder/'summary.json').write_text(json.dumps(metrics, indent=2)+'\n')
    return metrics


def run(folder, phase):
    rows = json.loads((compare.ROOT/'evals/reel_scripts/briefs.json').read_text())['briefs']
    if len(rows) != 30 or len({r['id'] for r in rows}) != 30:
        raise ValueError('Expected 30 unique briefs.')
    metadata = manifest_for(rows)
    if folder.is_symlink():
        raise ValueError('Refusing a symlink output directory.')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder/'manifest.json'
    if path.exists() and json.loads(path.read_text())['fingerprint'] != metadata['fingerprint']:
        raise ValueError('Configuration changed. Use a new run directory.')
    if not path.exists():
        path.write_text(json.dumps(metadata, indent=2)+'\n')
    keys = compare.credentials()
    phases = PHASES if phase == 'all' else [phase]
    for item in phases:
        run_phase(folder, item, rows, keys)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--phase', choices=['all', *PHASES], default='all')
    args = parser.parse_args()
    if args.run:
        run(args.out, args.phase)
    else:
        print(json.dumps(summarize(args.out), indent=2))
