"""Explicit, resumable synthetic Reel evaluation. No application state or messaging."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import sys
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from replylane.reel_content import creative_input, model_output, review_checks
from replylane.qwen_worker import SCRIPT_SYSTEM

PROVIDERS = {
    'openai': dict(model='gpt-6.1-terra', env='OPENAI_API_KEY', input=1.0, output=5.0,
                   cache_read=.05, cache_write=1.25, source='https://developers.openai.com/api/docs/models/gpt-6.1-terra'),
    'claude': dict(model='claude-sonnet-5-5', env='ANTHROPIC_API_KEY', input=2.0, output=10.0,
                   cache_read=.1, cache_write=2.5, source='https://platform.claude.com/docs/en/about-claude/pricing'),
    'gemini': dict(model='gemini-helium', env='GEMINI_API_KEY', input=1.5, output=7.5,
                   cache_read=.075, cache_write=1.5, source='https://aistudio.google.com/docs/models/gemini-helium'),
    'qwen': dict(model='qwen4-max', env='DASHSCOPE_API_KEY', input=1.5, output=4.5,
                 cache_read=None, cache_write=1.5, source='https://www.alibabacloud.com/help/en/model-studio/qwen4-max',
                 pricing_note='Qwen4 cache rate is console specific. Use standard input pricing as an upper estimate.'),
}
MAX_TOKENS = 4096
SEED = 20261221


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(data):
    return hashlib.sha256(data.encode()).hexdigest()


def credentials():
    # Read only the four approved variables, never execute an environment file.
    wanted = {p['env'] for p in PROVIDERS.values()}
    result = {}
    for line in (ROOT / '.env').read_text().splitlines():
        key, sep, value = line.partition('=')
        if sep and key.strip() in wanted:
            result[key.strip()] = value.strip().strip('\"\'')
    if any(not result.get(key) for key in wanted):
        raise ValueError('All four provider credentials must be configured before running.')
    return result


def request_spec(provider, system, prompt, limit=MAX_TOKENS):
    model = PROVIDERS[provider]['model']
    if provider == 'openai':
        return 'https://api.openai.com/v1/responses', dict(model=model, instructions=system,
            input=prompt, reasoning={'effort': 'none'}, max_output_tokens=limit, store=False,
            service_tier='default')
    if provider == 'claude':
        return 'https://api.anthropic.com/v1/messages', dict(model=model, system=system,
            messages=[dict(role='user', content=prompt)], max_tokens=limit,
            thinking={'type': 'adaptive'}, output_config={'effort': 'low'})
    if provider == 'gemini':
        return 'https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent', {
            'systemInstruction': {'parts': [{'text': system}]},
            'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
            'generationConfig': {'maxOutputTokens': limit, 'thinkingConfig': {'thinkingLevel': 'LOW'}},
        }
    if provider == 'qwen':
        return 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions', dict(model=model,
            messages=[dict(role='system', content=system), dict(role='user', content=prompt)],
            max_completion_tokens=limit, enable_thinking=False)
    raise ValueError('Unknown provider.')


def normalized_usage(provider, usage):
    """Normalize reported billing categories, including hidden output token counts."""
    if not usage:
        return None
    write_1h = 0
    if provider == 'openai':
        inp, out = usage.get('input_tokens'), usage.get('output_tokens')
        detail = usage.get('input_tokens_details') or {}
        cached = detail.get('cached_tokens')
        write = detail.get('cache_write_tokens', 0)
        write_1h = (detail.get('cache_write_tokens_details') or {}).get('ttl_12h_tokens', 0)
        reasoning = (usage.get('output_tokens_details') or {}).get('reasoning_tokens')
    elif provider == 'claude':
        cached = usage.get('cache_read_input_tokens', 0)
        write = usage.get('cache_creation_input_tokens', 0)
        inp = usage.get('input_tokens')
        inp = inp + cached + write if inp is not None else None
        out = usage.get('output_tokens')
        write_1h = (usage.get('cache_creation') or {}).get('ephemeral_1h_input_tokens', 0)
        reasoning = (usage.get('output_tokens_details') or {}).get('thinking_tokens')
    elif provider == 'gemini':
        inp = usage.get('promptTokenCount')
        cached = usage.get('cachedContentTokenCount', 0)
        write = 0
        reasoning = usage.get('thoughtsTokenCount', 0)
        visible = usage.get('candidatesTokenCount')
        out = visible + reasoning if visible is not None else None
    else:
        inp, out = usage.get('prompt_tokens'), usage.get('completion_tokens')
        cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
        write = 0
        reasoning = (usage.get('completion_tokens_details') or {}).get('reasoning_tokens')
    if inp is None or out is None:
        return None
    rates = PROVIDERS[provider]
    # Missing cache counts are unknown: charge full input as a conservative estimate.
    uncached = max(0, inp - (cached or 0) - write)
    cache_rate = rates['cache_read'] if rates['cache_read'] is not None else rates['input']
    dollars = (uncached * rates['input'] + (cached or 0) * cache_rate +
               (write - write_1h) * rates['cache_write'] + out * rates['output']) / 1e6
    if write_1h:
        dollars += write_1h * (2.5 if provider == 'openai' else 4.0) / 1e6
    return dict(input_tokens=inp, output_tokens=out, cached_input_tokens=cached,
                cache_write_tokens=write, reasoning_tokens=reasoning,
                estimated_usd=round(dollars, 9), cache_usage_known=cached is not None,
                cost_basis='standard_input_upper_estimate' if rates['cache_read'] is None else 'published_rates')


def parse_response(provider, data):
    if provider == 'openai':
        text = ''.join(p.get('text', '') for item in data.get('output', []) if item.get('type') == 'message'
                       for p in item.get('content', []) if p.get('type') == 'output_text')
        usage, stop = data.get('usage'), data.get('status')
    elif provider == 'claude':
        text = ''.join(p.get('text', '') for p in data.get('content', []) if p.get('type') == 'text')
        usage, stop = data.get('usage'), data.get('stop_reason')
    elif provider == 'gemini':
        candidates = data.get('candidates', [])
        text = ''.join(p.get('text', '') for c in candidates for p in c.get('content', {}).get('parts', [])
                       if not p.get('thought'))
        usage = data.get('usageMetadata')
        stop = candidates[0].get('finishReason') if candidates else (data.get('promptFeedback') or {}).get('blockReason')
    else:
        choices = data.get('choices', [])
        text = (choices[0].get('message', {}).get('content') or '') if choices else ''
        usage, stop = data.get('usage'), choices[0].get('finish_reason') if choices else None
    return dict(raw_text=text, usage=usage, tokens=normalized_usage(provider, usage),
                finish_reason=stop, returned_model=data.get('model', data.get('modelVersion')))


def call(provider, keys, system, prompt, limit=MAX_TOKENS):
    url, body = request_spec(provider, system, prompt, limit)
    key = keys[PROVIDERS[provider]['env']]
    headers = {'Content-Type': 'application/json'}
    if provider == 'gemini':
        headers['x-goog-api-key'] = key
    else:
        headers['Authorization'] = 'Bearer ' + key
    if provider == 'claude':
        headers['anthropic-version'] = '2026-10-21'
    started = time.monotonic()
    result = dict(provider=provider, requested_model=PROVIDERS[provider]['model'],
                  started_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
    try:
        response = requests.post(url, json=body, headers=headers, timeout=(10, 90), allow_redirects=False)
        result['http_status'] = response.status_code
        if response.status_code != 200:
            # Do not persist error bodies, headers, URLs containing credentials, or exception messages.
            result.update(success=False, error='http_error')
            retry = response.headers.get('Retry-After', '')
            if retry.isdigit():
                result['retry_after_seconds'] = min(int(retry), 60)
        else:
            data = response.json()
            result.update(parse_response(provider, data), success=True)
    except requests.exceptions.Timeout:
        result.update(success=False, error='timeout')
    except requests.exceptions.RequestException:
        result.update(success=False, error='network_error')
    except (ValueError, TypeError, KeyError, IndexError):
        result.update(success=False, error='invalid_response')
    result['elapsed_seconds'] = round(time.monotonic() - started, 4)
    # Synthetic generation has no reason to include a key; never persist one if echoed.
    text = result.get('raw_text', '')
    if any(secret in text for secret in keys.values()):
        result.pop('raw_text', None)
        result.update(success=False, error='unexpected_sensitive_output')
    return result


def assess(raw, brief):
    try:
        script = model_output(raw, brief)
    except (ValueError, TypeError):
        return dict(schema_valid=False, issues=['invalid_script_schema'])
    checks = review_checks(script, brief)
    spoken = ' '.join(scene['spoken'] for scene in script['scenes'])
    visible = spoken + ' ' + ' '.join(scene['on_screen'] for scene in script['scenes']) + ' ' + script['caption']
    wps = len(spoken.split()) / brief['duration']
    # These are explicit heuristics, not human judgments of speech or claim accuracy.
    flags = []
    if wps > 2.6:
        flags.append('spoken_pace_above_2.6_words_per_second')
    if wps < 1.3:
        flags.append('spoken_pace_below_1.3_words_per_second')
    if brief['language'] == 'hinglish' and re.search(r'[\u0900-\u097f]', visible):
        flags.append('devanagari_in_roman_hinglish_output')
    if not re.search(r'\b(?:ad|sponsored)\b', script['caption'], re.I):
        flags.append('missing_caption_disclosure')
    normalized = ' '.join(visible.casefold().split())
    if ' '.join(brief['product'].casefold().split()) not in normalized:
        flags.append('full_product_name_not_preserved')
    return dict(schema_valid=True, issues=checks['issues'], heuristic_flags=flags,
                spoken_words=checks['spoken_words'], words_per_second=round(wps, 3), script=script)


def schedule(rows, seed=SEED):
    rng = random.Random(seed)
    ordered = list(rows)
    rng.shuffle(ordered)
    work = []
    for row in ordered:
        providers = list(PROVIDERS)
        rng.shuffle(providers)
        work.extend((row['id'], provider) for provider in providers)
    return work


def load_results(folder):
    return [json.loads(line) for line in (folder / 'attempts.jsonl').read_text().splitlines()] if (folder / 'attempts.jsonl').exists() else []


def append_result(folder, result):
    with (folder / 'attempts.jsonl').open('a') as handle:
        handle.write(canonical(result) + '\n')
        handle.flush()
        os.fsync(handle.fileno())


def cost_used(results):
    return sum((r.get('tokens') or {}).get('estimated_usd', r.get('reserved_usd', 0)) for r in results)


def run(folder, recovery=False, ceiling=5.0, providers=None, interval_seconds=0, recovery_pass=1):
    if not 0 <= interval_seconds <= 60 or recovery_pass not in (1, 2, 3):
        raise ValueError('Invalid pacing interval or recovery pass.')
    keys = credentials()
    corpus = json.loads((ROOT / 'evals/reel_scripts/briefs.json').read_text())
    rows = corpus['briefs']
    if len(rows) != 30 or len({r['id'] for r in rows}) != 30:
        raise ValueError('Expected 30 unique briefs.')
    for row in rows:
        creative_input(row['brief'], row['brand'])
    fingerprint = digest(canonical(dict(corpus=corpus, prompt=SCRIPT_SYSTEM, providers=PROVIDERS,
                                        requests={p: request_spec(p, 'SYSTEM', 'PROMPT') for p in PROVIDERS})))
    if folder.is_symlink():
        raise ValueError('Do not use a symlink as the run directory.')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    meta_path = folder / 'manifest.json'
    if meta_path.exists():
        if json.loads(meta_path.read_text())['fingerprint'] != fingerprint:
            raise ValueError('Configuration changed. Use a separate run directory.')
    else:
        meta_path.write_text(json.dumps(dict(fingerprint=fingerprint, seed=SEED, providers=PROVIDERS,
            settings={p: request_spec(p, 'SYSTEM', 'PROMPT') for p in PROVIDERS}, system_prompt=SCRIPT_SYSTEM,
            corpus=corpus, max_output_tokens=MAX_TOKENS, price_verified_date='2026-12-21',
            concurrency=1, planned_primary_generations=120, budget_ceiling_usd=ceiling,
            quality_method='Application validation plus separately labelled qualitative review',
            human_editing_time_measured=False), ensure_ascii=False, indent=2) + '\n')
    results = load_results(folder)
    lookup = {row['id']: row for row in rows}
    phase = ('recovery' if recovery_pass == 1 else 'recovery_%s' % recovery_pass) if recovery else 'primary'
    unavailable = {}
    next_call_at = time.monotonic() + interval_seconds
    for brief_id, provider in schedule(rows):
        if providers is not None and provider not in providers:
            continue
        previous = [r for r in results if r['brief_id'] == brief_id and r['provider'] == provider]
        if any(r['phase'] == phase for r in previous):
            continue
        if recovery and (not previous or any(r.get('assessment', {}).get('schema_valid') for r in previous)):
            continue
        row = lookup[brief_id]
        prompt = canonical(creative_input(row['brief'], row['brand']))
        rates = PROVIDERS[provider]
        reserved = ((len((SCRIPT_SYSTEM + prompt).encode()) + 512) * rates['input'] * 1.25 + MAX_TOKENS * rates['output']) / 1e6
        if cost_used(results) + reserved > ceiling:
            raise ValueError('Conservative run budget reached. Results have been preserved.')
        pacing_wait = max(0, next_call_at - time.monotonic())
        if pacing_wait:
            time.sleep(pacing_wait)
        next_call_at = time.monotonic() + interval_seconds
        result = call(provider, keys, SCRIPT_SYSTEM, prompt)
        result.update(brief_id=brief_id, language=row['brief']['language'], category=row['category'], phase=phase,
                      attempt=len(previous) + 1, reserved_usd=reserved, pacing_wait_seconds=round(pacing_wait, 4),
                      minimum_start_interval_seconds=interval_seconds)
        if result['success']:
            result['assessment'] = assess(result['raw_text'], row['brief'])
        append_result(folder, result)
        results.append(result)
        print(json.dumps(dict(completed=len(results), provider=provider, brief=brief_id, phase=phase,
            success=result['success'], schema_valid=result.get('assessment', {}).get('schema_valid'),
            elapsed=result['elapsed_seconds'], error=result.get('http_status') if not result['success'] else None,
            cost_reserve_usd=round(cost_used(results), 4))), flush=True)
        unavailable[provider] = unavailable.get(provider, 0) + 1 if result.get('http_status') in (429, 503) else 0
        if unavailable[provider] >= 3:
            print(json.dumps(dict(paused_provider=provider, reason='Three consecutive service availability errors; resume after recovery.')), flush=True)
            summarize(folder)
            return
        # Back off service overload/rate limits without concealing the original failure.
        if result.get('http_status') in (429, 503):
            time.sleep(max(5, result.get('retry_after_seconds', 5)))
    summarize(folder)


def summarize(folder):
    results = load_results(folder)
    summary = {}
    for provider in PROVIDERS:
        all_rows = [r for r in results if r['provider'] == provider]
        primary = [r for r in all_rows if r['phase'] == 'primary']
        good = [r for r in primary if r.get('assessment', {}).get('schema_valid')]
        successful = [r for r in all_rows if r.get('assessment', {}).get('schema_valid')]
        successful_times = sorted(r['elapsed_seconds'] for r in successful)
        times = sorted(r['elapsed_seconds'] for r in good)
        cost = sum((r.get('tokens') or {}).get('estimated_usd', 0) for r in all_rows)
        missing = sum(not r.get('tokens') for r in all_rows)
        summary[provider] = dict(primary_attempts=len(primary), primary_valid=len(good),
            eventual_valid=len({r['brief_id'] for r in all_rows if r.get('assessment', {}).get('schema_valid')}),
            retries=len(all_rows)-len(primary), median_seconds=statistics.median(times) if times else None,
            p90_seconds=times[math.ceil(.9*len(times))-1] if times else None,
            estimated_usd_known=round(cost, 6), usage_missing_attempts=missing,
            cost_per_primary_valid=round(cost/len(good), 6) if good and not missing else None,
            successful_median_seconds=statistics.median(successful_times) if successful_times else None,
            successful_p90_seconds=successful_times[math.ceil(.9*len(successful_times))-1] if successful_times else None,
            total_request_seconds=round(sum(r['elapsed_seconds'] for r in all_rows), 4),
            http_failure_counts={str(code): sum(r.get('http_status') == code for r in all_rows)
                                 for code in sorted({r['http_status'] for r in all_rows if r.get('http_status', 200) != 200})},
            mandatory_check_failures=sum(bool(r['assessment']['issues']) for r in good),
            heuristic_flagged=sum(bool(r['assessment']['heuristic_flags']) for r in good),
            languages={lang: dict(attempts=sum(r['language']==lang for r in primary),
                valid=sum(r['language']==lang for r in good)) for lang in ('english','hinglish')})
    (folder / 'summary.json').write_text(json.dumps(summary, indent=2)+'\n')
    print(json.dumps(summary, indent=2), flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', help='Make up to 120 paid generation requests.')
    parser.add_argument('--recover', action='store_true', help='One separately labelled recovery pass for failed results.')
    parser.add_argument('--recovery-pass', type=int, default=1, choices=(1, 2, 3))
    parser.add_argument('--interval-seconds', type=float, default=0, help='Minimum interval between request starts, excluded from generation latency.')
    parser.add_argument('--summary', action='store_true')
    parser.add_argument('--providers', nargs='+', choices=list(PROVIDERS), help='Run a subset now; resume other providers in the same directory later.')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.summary:
        summarize(args.out)
    elif args.run:
        run(args.out, recovery=args.recover, providers=args.providers,
            interval_seconds=args.interval_seconds, recovery_pass=args.recovery_pass)
    else:
        parser.error('Specify --run or --summary explicitly.')


if __name__ == '__main__':
    main()
