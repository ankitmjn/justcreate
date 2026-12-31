"""Offline checks for measurement correctness and credential handling."""
import json
from pathlib import Path

import pytest
import requests

from scripts import reel_compare as compare


def test_billing_includes_thinking_once_and_accounts_for_cache():
    openai = compare.normalized_usage('openai', dict(input_tokens=1000, output_tokens=500,
        input_tokens_details=dict(cached_tokens=200, cache_write_tokens=100,
                                 cache_write_tokens_details=dict(ttl_12h_tokens=40)),
        output_tokens_details=dict(reasoning_tokens=100)))
    assert openai['estimated_usd'] == pytest.approx((700 + 10 + 60*1.25 + 40*2.5 + 2500)/1e6)
    claude = compare.normalized_usage('claude', dict(input_tokens=700, output_tokens=500,
        cache_read_input_tokens=200, cache_creation_input_tokens=100,
        cache_creation=dict(ephemeral_1h_input_tokens=40), output_tokens_details=dict(thinking_tokens=100)))
    assert claude['input_tokens'] == 1000
    assert claude['estimated_usd'] == pytest.approx((1400 + 20 + 60*2.5 + 40*4 + 5000)/1e6)
    gemini = compare.normalized_usage('gemini', dict(promptTokenCount=1000, cachedContentTokenCount=200,
        candidatesTokenCount=400, thoughtsTokenCount=100))
    assert gemini['output_tokens'] == 500
    assert gemini['estimated_usd'] == pytest.approx((800*1.5 + 200*.075 + 500*7.5)/1e6)
    qwen = compare.normalized_usage('qwen', dict(prompt_tokens=1000, completion_tokens=500,
        prompt_tokens_details=dict(cached_tokens=200), completion_tokens_details=dict(reasoning_tokens=100)))
    assert qwen['estimated_usd'] == pytest.approx((1000*1.5 + 500*4.5)/1e6)
    assert qwen['cost_basis'] == 'standard_input_upper_estimate'


def test_missing_usage_is_unknown_and_unknown_cache_is_not_a_discount():
    assert compare.normalized_usage('openai', None) is None
    assert compare.normalized_usage('gemini', {'promptTokenCount': 100}) is None
    measured = compare.normalized_usage('openai', dict(input_tokens=1000, output_tokens=500))
    assert measured['cache_usage_known'] is False
    assert measured['estimated_usd'] == .0035


@pytest.mark.parametrize('provider,payload', [
    ('openai', {'output': [{'type': 'reasoning', 'summary': ['DO NOT RETAIN']},
                          {'type': 'message', 'content': [{'type': 'output_text', 'text': 'OK'}]}]}),
    ('claude', {'content': [{'type': 'thinking', 'thinking': 'DO NOT RETAIN'}, {'type': 'text', 'text': 'OK'}]}),
    ('gemini', {'candidates': [{'content': {'parts': [{'thought': True, 'text': 'DO NOT RETAIN'}, {'text': 'OK'}]}}]}),
    ('qwen', {'choices': [{'message': {'content': 'OK', 'reasoning_content': 'DO NOT RETAIN'}}]}),
])
def test_persist_only_final_text_and_usage(provider, payload):
    result = compare.parse_response(provider, payload)
    assert result['raw_text'] == 'OK'
    assert 'DO NOT RETAIN' not in json.dumps(result)


def test_schedule_contains_all_pairs_once_reproducibly():
    rows = json.loads((compare.ROOT / 'evals/reel_scripts/briefs.json').read_text())['briefs']
    ordered = compare.schedule(rows)
    assert len(ordered) == len(set(ordered)) == 120
    assert set(ordered) == {(r['id'], p) for r in rows for p in compare.PROVIDERS}
    assert ordered == compare.schedule(rows)
    assert ordered != compare.schedule(rows, 99)


def test_failures_do_not_expose_provider_error_messages(monkeypatch):
    keys = {p['env']: 'SECRET_CANARY' for p in compare.PROVIDERS.values()}
    class ErrorResponse:
        status_code = 403
        headers = {}
        def json(self):
            raise AssertionError('Error body must not be read or persisted.')
    monkeypatch.setattr(compare.requests, 'post', lambda *a, **kw: ErrorResponse())
    result = compare.call('openai', keys, 'system', 'prompt')
    assert result['success'] is False and result['http_status'] == 403
    assert 'SECRET_CANARY' not in json.dumps(result)


def test_success_that_echoes_secret_is_not_persisted(monkeypatch):
    keys = {p['env']: 'SECRET_CANARY' for p in compare.PROVIDERS.values()}
    class Response:
        status_code = 200
        def json(self):
            return {'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'SECRET_CANARY'}]}]}
    monkeypatch.setattr(compare.requests, 'post', lambda *a, **kw: Response())
    result = compare.call('openai', keys, 'system', 'prompt')
    assert result['error'] == 'unexpected_sensitive_output'
    assert 'SECRET_CANARY' not in json.dumps(result)


def test_invalid_output_is_not_repaired_or_replaced():
    brief = json.loads((compare.ROOT / 'evals/reel_scripts/briefs.json').read_text())['briefs'][0]['brief']
    assert compare.assess('```json\n{"scenes":[]}\n```', brief)['schema_valid'] is False
    assert compare.assess('{}', brief)['schema_valid'] is False


def test_summary_retains_failed_primary_and_unknown_retry_cost(tmp_path):
    base = dict(provider='openai', brief_id='JC01_english', language='english', elapsed_seconds=2)
    compare.append_result(tmp_path, dict(base, phase='primary', success=False, reserved_usd=.02))
    compare.append_result(tmp_path, dict(base, phase='recovery', success=True,
        assessment={'schema_valid': True, 'issues': [], 'heuristic_flags': []}, tokens={'estimated_usd': .01}))
    result = compare.summarize(tmp_path)['openai']
    assert result['primary_valid'] == 0 and result['eventual_valid'] == 1
    assert result['usage_missing_attempts'] == 1 and result['cost_per_primary_valid'] is None
    assert compare.cost_used(compare.load_results(tmp_path)) == pytest.approx(.03)


def test_resume_never_repeats_completed_requests(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, 'credentials', lambda: {'dummy': 'unused'})
    calls = []
    def fake_call(provider, *args):
        calls.append(provider)
        return dict(provider=provider, success=True, raw_text='{}', elapsed_seconds=1,
                    tokens={'estimated_usd': .001})
    monkeypatch.setattr(compare, 'call', fake_call)
    compare.run(tmp_path)
    compare.run(tmp_path)
    assert len(calls) == 120
    assert len(compare.load_results(tmp_path)) == 120


def test_unavailable_provider_pauses_without_claiming_remaining_briefs_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, 'credentials', lambda: {'dummy': 'unused'})
    monkeypatch.setattr(compare.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(compare, 'call', lambda provider, *args: dict(provider=provider,
        success=False, http_status=503, elapsed_seconds=1))
    compare.run(tmp_path, providers=['gemini'])
    results = compare.load_results(tmp_path)
    assert len(results) == 3
    assert all(r['provider'] == 'gemini' for r in results)
    summary = json.loads((tmp_path / 'summary.json').read_text())['gemini']
    assert summary['primary_attempts'] == 3 and summary['primary_valid'] == 0
    assert summary['usage_missing_attempts'] == 3


def test_recovery_skips_successes_and_retains_distinct_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, 'credentials', lambda: {})
    monkeypatch.setattr(compare.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(compare, 'call', lambda provider, *args: dict(provider=provider,
        success=False, http_status=503, elapsed_seconds=1))
    compare.run(tmp_path, providers=['gemini'])
    monkeypatch.setattr(compare, 'call', lambda provider, *args: dict(provider=provider,
        success=True, http_status=200, elapsed_seconds=2, raw_text='valid', tokens={'estimated_usd': .01}))
    monkeypatch.setattr(compare, 'assess', lambda *args: dict(schema_valid=True, issues=[], heuristic_flags=[]))
    compare.run(tmp_path, providers=['gemini'], recovery=True)
    compare.run(tmp_path, providers=['gemini'], recovery=True, recovery_pass=2)
    results = compare.load_results(tmp_path)
    assert len(results) == 6
    assert sum(r['phase'] == 'primary' for r in results) == 3
    assert sum(r['phase'] == 'recovery' for r in results) == 3
    assert all(r['attempt'] == 2 for r in results if r['phase'] == 'recovery')


def test_report_distinguishes_recovered_script_from_first_attempt(tmp_path):
    import csv
    from scripts import reel_compare_report as report
    (tmp_path / 'provider_map.json').write_text(json.dumps([dict(candidate_id='C001', brief_id='B1', provider='gemini')]))
    (tmp_path / 'manifest.json').write_text(json.dumps(dict(providers=compare.PROVIDERS,
        corpus={'briefs': [dict(id='B1', brief={'language': 'english'})]})))
    base = dict(provider='gemini', brief_id='B1', language='english')
    compare.append_result(tmp_path, dict(base, phase='primary', attempt=1, success=False, elapsed_seconds=1))
    compare.append_result(tmp_path, dict(base, phase='recovery', attempt=2, success=True, elapsed_seconds=2,
        tokens=dict(estimated_usd=.01, cost_basis='published_rates'),
        assessment=dict(schema_valid=True, issues=[], heuristic_flags=[], spoken_words=40, words_per_second=2)))
    metrics = report.report(tmp_path)['gemini']
    assert metrics['generated'] == 1 and metrics['primary_valid'] == 0
    with (tmp_path / 'comparison.csv').open() as handle:
        row = next(csv.DictReader(handle))
    assert row['primary_status'] == 'failed' and row['eventual_status'] == 'valid'
    assert row['selected_attempt'] == '2' and row['usage_missing_attempts'] == '1'
    assert row['successful_elapsed_seconds'] == '2' and row['primary_elapsed_seconds'] == '1'
    assert row['human_editing_seconds'] == ''
